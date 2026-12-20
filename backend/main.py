# FILE: backend/main.py
"""CodeAgent (AI Studio) FastAPI sunucusu.

Tek kullanıcılı (local-first) çalışma alanının tüm REST ve SSE uç noktaları:
ayarlar, stiller, projeler (RAG), dallanmalı sohbet akışı, MCP bağlayıcıları,
PromptRefiner ve otonom ajan çalıştırmaları. Sözleşme: API_CONTRACT.md
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Literal, Optional, Tuple

import httpx

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from backend.database import (DATA_DIR, SECRET_SETTING_KEYS, AgentRun, Chat, McpServer, Message, Project, ProjectFile, Style,
                              agent_run_to_dict, chat_to_dict, dispose_db, dumps, get_all_settings, init_db,
                              mcp_server_to_dict, message_to_dict, project_file_to_dict, project_to_dict,
                              session_scope, style_to_dict, update_settings, utcnow)
from backend.file_processor import KNOWLEDGE_BASE, FileProcessingError, extract_text_from_path
from backend.services import upload_store
from backend.services.file_parser import (MAX_UPLOAD_BYTES, MAX_UPLOAD_SIZE_MB, ParseError, missing_optional_packages,
                                          stream_upload_to_disk)
from backend.llm_client import (AVAILABLE_MODELS, LLMError, build_system_prompt, count_message_tokens,
                                count_tokens, make_client, trim_history)
from backend.long_project_engine import RUN_MANAGER, RUNS_DIR
from backend.mcp_client import (MCP_MANAGER, TOOL_SELECTION_THRESHOLD, is_github_server, parse_mcp_config,
                                select_tools)
from backend.notifier import Notifier, NotifierError, SmtpConfig, send_ntfy
from backend.services import cleanup_service, github_ops, security_guard
from backend.services import auth as access_auth
from backend.services.auth import AuthMiddleware, is_auth_configured, provided_token, request_authorized
from backend.project_merger import ProjectMerger, safe_relpath
from backend.prompt_refiner import build_spec, generate_questions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ai_studio.main")


class _TokenRedactFilter(logging.Filter):
    """Erişim günlüğündeki `?token=...` değerlerini gizler (belirteç konsola düz yazılmasın)."""

    _pattern = re.compile(r"(token=)[^&\s\"]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args and isinstance(record.args, tuple):
            record.args = tuple(self._pattern.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(_TokenRedactFilter())

VERSION = "1.6.3"
UPLOAD_DIR: Path = DATA_DIR / "uploads"
FRONTEND_DIST: Path = Path(__file__).resolve().parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Uygulama yaşam döngüsü: veritabanı, MCP sunucuları ve temizlik.

    Yields:
        None
    """
    try:
        await init_db()
        if access_auth.lan_mode():
            try:
                access_auth.ensure_token()  # LAN modunda belirteçsiz (korumasız) açılmasın
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not create access token: %s", exc)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        upload_store.UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
        missing = missing_optional_packages()
        if missing:
            logger.warning("Missing optional packages (related formats cannot be read): %s — install: "
                           "pip install -r backend/requirements.txt", ", ".join(missing))
        logger.info("Upload folder: %s · limit %d MB", upload_store.UPLOADS_ROOT, MAX_UPLOAD_SIZE_MB)
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        MCP_MANAGER.github_token = str((await get_all_settings()).get("github_token") or "")
        asyncio.create_task(_start_enabled_mcp_servers())
    except Exception as exc:
        logger.exception("Startup error: %s", exc)
        raise
    yield
    try:
        await RUN_MANAGER.shutdown()
        await MCP_MANAGER.stop_all()
    finally:
        await dispose_db()


async def _start_enabled_mcp_servers() -> None:
    """Etkin MCP sunucularını arka planda başlatır."""
    try:
        async with session_scope() as session:
            servers = (await session.execute(select(McpServer).where(McpServer.enabled.is_(True)))).scalars().all()
            configs = [(s.id, s.name, s.command, list(s.args or []), dict(s.env or {})) for s in servers]
        for cfg in configs:
            await MCP_MANAGER.start(*cfg)
    except Exception as exc:
        logger.error("Could not start MCP servers: %s", exc)


app = FastAPI(title="CodeAgent", version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173",
                                                  "http://localhost:8000", "http://127.0.0.1:8000"],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
# LAN modu (LAN_MODE=true + APP_ACCESS_TOKEN) — yalnızca /api yollarını belirteçle korur.
app.add_middleware(AuthMiddleware)


@app.exception_handler(FileProcessingError)
async def _file_error_handler(_: Request, exc: FileProcessingError) -> JSONResponse:
    """Dosya işleme hatalarını 400 olarak döndürür.

    Args:
        _: İstek.
        exc: Hata.

    Returns:
        JSONResponse: Hata yanıtı.
    """
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Beklenmeyen hataları günlüğe tam ayrıntıyla yazar ve arayüze okunabilir mesaj döndürür.

    Args:
        request: İstek.
        exc: Hata.

    Returns:
        JSONResponse: 500 ve `{detail}`.
    """
    logger.exception("Unhandled error: %s %s", request.method, request.url.path)
    hint = ""
    if isinstance(exc, ModuleNotFoundError):
        hint = (f" — '{exc.name}' paketi kurulu değil. Çalıştırın: "
                "backend\\.venv\\Scripts\\pip install -r backend\\requirements.txt")
    return JSONResponse(status_code=500, content={"detail": f"Sunucu hatası: {type(exc).__name__}: {exc}{hint}"})


@app.exception_handler(ParseError)
async def _parse_error_handler(_: Request, exc: ParseError) -> JSONResponse:
    """Ayrıştırma/boyut hatalarını döndürür (sınır aşımı 413, diğerleri 400).

    Args:
        _: İstek.
        exc: Hata.

    Returns:
        JSONResponse: Hata yanıtı.
    """
    code = 413 if "sınırını aş" in str(exc) else 400
    return JSONResponse(status_code=code, content={"detail": str(exc)})


@app.exception_handler(upload_store.UploadError)
async def _upload_error_handler(_: Request, exc: upload_store.UploadError) -> JSONResponse:
    """Yükleme bulunamadı / geçersiz yol hatalarını döndürür.

    Args:
        _: İstek.
        exc: Hata.

    Returns:
        JSONResponse: 404 veya 400.
    """
    code = 404 if "bulunamadı" in str(exc) else 400
    return JSONResponse(status_code=code, content={"detail": str(exc)})


def sse(event: str, data: Any) -> str:
    """SSE çerçevesi üretir.

    Args:
        event: Olay adı.
        data: JSON'a çevrilecek veri.

    Returns:
        str: `event:`/`data:` çerçevesi.
    """
    return f"event: {event}\ndata: {dumps(data)}\n\n"


SSE_HEADERS: Dict[str, str] = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


# ---------------------------------------------------------------------------
# Sağlık ve ayarlar
# ---------------------------------------------------------------------------

def _public_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Gizli alanları maskeleyerek ayarları sözleşme biçimine getirir.

    Args:
        settings: Etkin ayarlar.

    Returns:
        Dict[str, Any]: `Settings` şeması.
    """
    key = str(settings.get("api_key") or "")
    masked = (key[:6] + "****" + key[-4:]) if len(key) > 12 else ("****" if key else "")
    gh_token = str(settings.get("github_token") or "")
    language = str(settings.get("language") or "tr")
    return {
        "api_key_set": bool(key), "api_key_masked": masked, "base_url": settings["base_url"],
        "model": settings["model"], "available_models": AVAILABLE_MODELS,
        "temperature": float(settings["temperature"]), "max_tokens": int(settings["max_tokens"]),
        "chunk_token_budget": int(settings["chunk_token_budget"]), "strict_mode": bool(settings["strict_mode"]),
        "email_on_complete": bool(settings["email_on_complete"]), "smtp_host": settings["smtp_host"],
        "smtp_port": int(settings["smtp_port"]), "smtp_use_tls": bool(settings["smtp_use_tls"]),
        "smtp_user": settings["smtp_user"], "smtp_password_set": bool(settings.get("smtp_password")),
        "smtp_from": settings["smtp_from"], "smtp_to": settings["smtp_to"],
        "max_upload_mb": MAX_UPLOAD_SIZE_MB, "attach_char_budget": upload_store.MAX_ATTACH_CHARS,
        "language": language if language in ("tr", "en") else "tr",
        "github_token_set": bool(gh_token), "github_token_masked": security_guard.mask_secret(gh_token),
        "ntfy_topic": str(settings.get("ntfy_topic") or ""), "ntfy_server": str(settings.get("ntfy_server") or ""),
        "workspace_dir": str(settings.get("workspace_dir") or ""), "setup_done": bool(settings.get("setup_done")),
        "secret_guard": "off" if settings.get("secret_guard") == "off" else "warn",
    }


class SettingsUpdate(BaseModel):
    """Ayar güncelleme gövdesi (tüm alanlar opsiyonel)."""

    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    temperature: Optional[float] = Field(None, ge=0, le=2)
    max_tokens: Optional[int] = Field(None, ge=64, le=131072)
    chunk_token_budget: Optional[int] = Field(None, ge=4000, le=200000)
    strict_mode: Optional[bool] = None
    email_on_complete: Optional[bool] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = Field(None, ge=1, le=65535)
    smtp_use_tls: Optional[bool] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None
    smtp_to: Optional[str] = None
    language: Optional[Literal["tr", "en"]] = None
    github_token: Optional[str] = None
    ntfy_topic: Optional[str] = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_-]*$")
    ntfy_server: Optional[str] = Field(None, max_length=200)
    workspace_dir: Optional[str] = Field(None, max_length=500)
    setup_done: Optional[bool] = None
    secret_guard: Optional[Literal["off", "warn"]] = None
    clear_github_token: Optional[bool] = None


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    """Sunucu sağlık durumu.

    Returns:
        Dict[str, Any]: `{status, version, llm_configured}`.
    """
    try:
        settings = await get_all_settings()
        return {"status": "ok", "version": VERSION, "llm_configured": bool(settings.get("api_key"))}
    except Exception as exc:
        return {"status": "degraded", "version": VERSION, "llm_configured": False, "error": str(exc)}


def _access_info(request: Request) -> Dict[str, Any]:
    """Telefon erişimi durumu (belirteç yalnızca bu bilgisayardan bakılınca açık gösterilir)."""
    token = access_auth.access_token() or ""
    local = access_auth.is_local_request(request)
    ips = access_auth.lan_addresses()
    return {
        "lan_mode": access_auth.lan_mode(), "protected": is_auth_configured(), "local": local,
        "token": token if local else "", "token_masked": security_guard.mask_secret(token),
        "token_set": bool(token), "token_source": access_auth.token_source(),
        "phone_urls": [f"http://{ip}:5173" for ip in ips],
    }


class AccessTokenIn(BaseModel):
    """Telefon erişim belirteci güncelleme gövdesi."""

    token: Optional[str] = Field(None, max_length=128)
    regenerate: bool = False


@app.get("/api/access")
async def access_status(request: Request) -> Dict[str, Any]:
    """Ayarlar → Telefon erişimi: LAN modu, belirteç ve telefon adresleri.

    Args:
        request: İstek.

    Returns:
        Dict[str, Any]: Durum.
    """
    return _access_info(request)


@app.post("/api/access/token")
async def access_set_token(body: AccessTokenIn, request: Request) -> Dict[str, Any]:
    """Telefon erişim belirtecini değiştirir veya yeniden üretir (yalnızca bu bilgisayardan).

    Args:
        body: `{token}` veya `{regenerate: true}`.
        request: İstek.

    Returns:
        Dict[str, Any]: Güncel durum.
    """
    if not access_auth.is_local_request(request):
        raise HTTPException(403, "Belirteç yalnızca uygulamanın çalıştığı bilgisayardan değiştirilebilir.")
    try:
        if body.regenerate:
            access_auth.generate_token()
        elif body.token is not None:
            access_auth.set_stored_token(body.token)
        else:
            raise HTTPException(400, "Yeni belirteç veya regenerate=true gönderin.")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _access_info(request)


@app.get("/api/auth/check")
async def auth_check(request: Request) -> Dict[str, Any]:
    """Arayüzün giriş (erişim belirteci) gerekip gerekmediğini ve verilen belirtecin geçerliliğini öğrenmesi için.

    Args:
        request: İstek (`Authorization: Bearer` veya `?token=`).

    Returns:
        Dict[str, Any]: `{required, authorized, token_given, language}`. `language`, bilgisayarda seçili arayüz
        dilidir; telefondaki giriş ekranı bu dilde gösterilir (gizli bilgi değildir).
    """
    required = is_auth_configured()
    try:
        language = str((await get_all_settings()).get("language") or "tr")
    except Exception:  # noqa: BLE001
        language = "tr"
    return {"required": required, "authorized": request_authorized(request),
            "token_given": bool(provided_token(request)),
            "language": language if language in ("tr", "en") else "tr"}


@app.get("/api/settings")
async def get_settings_endpoint() -> Dict[str, Any]:
    """Maskelenmiş ayarları döndürür.

    Returns:
        Dict[str, Any]: `Settings`.
    """
    return _public_settings(await get_all_settings())


@app.put("/api/settings")
async def put_settings(update: SettingsUpdate) -> Dict[str, Any]:
    """Ayarları günceller. Boş gönderilen gizli alanlar değiştirilmez.

    Args:
        update: Güncellenecek alanlar.

    Returns:
        Dict[str, Any]: Güncel `Settings`.
    """
    values = update.model_dump(exclude_none=True)
    clear_github = bool(values.pop("clear_github_token", False))
    for secret in SECRET_SETTING_KEYS:
        if secret in values:
            values[secret] = str(values[secret]).strip()
            if not values[secret]:
                values.pop(secret)
    if clear_github:
        values["github_token"] = ""
    if "base_url" in values:
        values["base_url"] = str(values["base_url"]).strip().rstrip("/")
    if "ntfy_server" in values:
        values["ntfy_server"] = str(values["ntfy_server"]).strip().rstrip("/") or "https://ntfy.sh"
    try:
        merged = await update_settings(values)
    except Exception as exc:
        raise HTTPException(500, f"Ayarlar kaydedilemedi: {exc}") from exc
    if "github_token" in values:
        MCP_MANAGER.github_token = str(merged.get("github_token") or "")
        _GITHUB_STATE.clear()
        asyncio.create_task(_restart_github_servers())
    return _public_settings(merged)


class LlmTestIn(BaseModel):
    """LLM bağlantı testi gövdesi (boş alanlar için kayıtlı ayarlar kullanılır)."""

    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None


@app.post("/api/settings/test-llm")
async def test_llm(body: LlmTestIn) -> Dict[str, Any]:
    """API anahtarını `/models` + 1 token'lık bir istekle doğrular.

    Args:
        body: Denenecek anahtar/adres/model (opsiyonel).

    Returns:
        Dict[str, Any]: `{ok, message, model_listed}`.
    """
    settings = await get_all_settings()
    key = (body.api_key or "").strip() or str(settings.get("api_key") or "")
    base = ((body.base_url or "").strip() or str(settings.get("base_url") or "")).rstrip("/")
    model = (body.model or "").strip() or str(settings.get("model") or "")
    if not key:
        return {"ok": False, "message": "API anahtarı girilmedi.", "model_listed": None}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10)) as client:
            resp = await client.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        return {"ok": False, "message": f"Sunucuya ulaşılamadı: {exc.__class__.__name__}", "model_listed": None}
    if resp.status_code in (401, 403):
        return {"ok": False, "message": f"Anahtar reddedildi (HTTP {resp.status_code}).", "model_listed": None}
    ids: List[str] = []
    if resp.status_code < 400:
        try:
            ids = [m.get("id") for m in resp.json().get("data", []) if isinstance(m, dict)]
        except ValueError:
            ids = []
    # /models her sağlayıcıda yok ve NVIDIA'da anahtarı her zaman doğrulamaz: 1 token'lık bir istek kesinleştirir.
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10)) as client:
            probe = await client.post(f"{base}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                      json={"model": model, "messages": [{"role": "user", "content": "ping"}],
                                            "max_tokens": 1, "stream": False})
    except httpx.HTTPError as exc:
        if resp.status_code < 400:
            return {"ok": True, "message": "Bağlantı başarılı (model isteği zaman aşımına uğradı).",
                    "model_listed": (model in ids) if ids else None}
        return {"ok": False, "message": f"Sunucuya ulaşılamadı: {exc.__class__.__name__}", "model_listed": None}
    listed = (model in ids) if ids else None
    if probe.status_code in (401, 403):
        return {"ok": False, "message": f"Anahtar reddedildi (HTTP {probe.status_code}).", "model_listed": listed}
    if probe.status_code == 429:
        return {"ok": True, "message": "Anahtar geçerli; ancak model şu an kota/hız sınırında (429).", "model_listed": listed}
    if probe.status_code >= 400:
        if resp.status_code < 400:
            return {"ok": True, "message": f"Anahtar geçerli; model isteği HTTP {probe.status_code} döndü — model "
                                          "kimliğini kontrol edin.", "model_listed": listed}
        return {"ok": False, "message": f"HTTP {probe.status_code}: {probe.text[:160]}", "model_listed": listed}
    return {"ok": True, "message": "Bağlantı başarılı.", "model_listed": listed}


@app.post("/api/settings/test-ntfy")
async def test_ntfy() -> Dict[str, Any]:
    """Kayıtlı ntfy konusuna test bildirimi gönderir.

    Returns:
        Dict[str, Any]: `{ok, message}`.
    """
    settings = await get_all_settings()
    try:
        message = await send_ntfy(str(settings.get("ntfy_server") or "https://ntfy.sh"),
                                  str(settings.get("ntfy_topic") or ""), "CodeAgent",
                                  "Test bildirimi: bildirimler çalışıyor.")
        return {"ok": True, "message": message}
    except NotifierError as exc:
        return {"ok": False, "message": str(exc)}


# ---------------------------------------------------------------------------
# GitHub bağlantısı
# ---------------------------------------------------------------------------

_GITHUB_STATE: Dict[str, Any] = {}


async def _restart_github_servers() -> None:
    """Belirteç değişince çalışan GitHub MCP sunucularını yeni belirteçle yeniden başlatır."""
    try:
        async with session_scope() as session:
            rows = (await session.execute(select(McpServer).where(McpServer.enabled.is_(True)))).scalars().all()
            configs = [(s.id, s.name, s.command, list(s.args or []), dict(s.env or {})) for s in rows
                       if is_github_server(s.name, s.command, list(s.args or []))]
        for cfg in configs:
            await MCP_MANAGER.start(*cfg)
    except Exception as exc:
        logger.warning("Could not restart GitHub MCP: %s", exc)


async def _github_mcp_state() -> Dict[str, Any]:
    """Kayıtlı GitHub MCP sunucularının durumunu toplar."""
    async with session_scope() as session:
        rows = (await session.execute(select(McpServer))).scalars().all()
        gh = [s for s in rows if is_github_server(s.name, s.command, list(s.args or []))]
        info = [(s.id, s.name, bool(s.enabled)) for s in gh]
    running = [i for i in info if MCP_MANAGER.runtime(i[0])["status"] == "running"]
    tools = sum(len(MCP_MANAGER.runtime(i[0])["tools"]) for i in running)
    error = next((MCP_MANAGER.runtime(i[0])["error"] for i in info if MCP_MANAGER.runtime(i[0])["error"]), None)
    return {"mcp_configured": bool(info), "mcp_enabled": any(i[2] for i in info), "mcp_running": bool(running),
            "mcp_tools": tools, "mcp_error": error}


async def _check_github_api(token: str) -> None:
    """Belirteci GitHub API'siyle doğrular ve sonucu `_GITHUB_STATE`'e yazar.

    Args:
        token: GitHub belirteci.
    """
    if not token:
        _GITHUB_STATE.update({"api_ok": False, "user": None, "message": "GitHub belirteci kayıtlı değil."})
    else:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=10)) as client:
                resp = await client.get("https://api.github.com/user", headers={
                    "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                    "User-Agent": "CodeAgent", "X-GitHub-Api-Version": "2022-11-28"})
            if resp.status_code == 200:
                login = resp.json().get("login")
                scopes = resp.headers.get("x-oauth-scopes", "")
                _GITHUB_STATE.update({"api_ok": True, "user": login,
                                      "message": f"Bağlı: {login}" + (f" · kapsamlar: {scopes}" if scopes else "")})
            elif resp.status_code == 401:
                _GITHUB_STATE.update({"api_ok": False, "user": None,
                                      "message": "Belirteç geçersiz veya süresi dolmuş (401)."})
            else:
                _GITHUB_STATE.update({"api_ok": False, "user": None,
                                      "message": f"GitHub HTTP {resp.status_code}: {resp.text[:120]}"})
        except httpx.HTTPError as exc:
            # Ağ yoksa belirteci geçersiz saymayız; MCP durumuna göre karar verilir.
            _GITHUB_STATE.update({"api_ok": None, "user": None,
                                  "message": f"GitHub'a ulaşılamadı: {exc.__class__.__name__}"})
    _GITHUB_STATE["checked_at"] = utcnow().isoformat()


async def _github_payload(token: str) -> Dict[str, Any]:
    """Durum yanıtını oluşturur."""
    mcp = await _github_mcp_state()
    api_ok = _GITHUB_STATE.get("api_ok")
    connected = bool(token) and (api_ok is True or (api_ok is None and mcp["mcp_running"]))
    return {"connected": connected, "token_set": bool(token), "token_masked": security_guard.mask_secret(token),
            "user": _GITHUB_STATE.get("user"), "api_ok": api_ok, "checked_at": _GITHUB_STATE.get("checked_at"),
            "message": _GITHUB_STATE.get("message", ""), **mcp}


async def _github_sources(chat_id: Optional[int], upload_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """GitHub'a yüklenebilecek kaynaklar (en yeni önce): sohbetin yüklemeleri, ajan çıktıları ve uygulamanın kendisi.

    Args:
        chat_id: Sohbet (None → yalnızca son çalıştırmalar).
        upload_ids: Sohbetteki yükleme kimlikleri.

    Returns:
        List[Dict[str, Any]]: `{id, label, name}`.
    """
    sources: List[Dict[str, Any]] = []
    for uid in upload_ids or []:
        try:
            meta = upload_store.load_meta(uid)
        except upload_store.UploadError:
            continue
        sources.append({"id": f"upload:{uid}", "label": f"Yüklenen dosya: {meta['name']} ({meta.get('file_count', 0)} dosya)",
                        "name": github_ops.suggest_repo_name(Path(meta["name"]).stem)})
    async with session_scope() as session:
        query = select(AgentRun).order_by(AgentRun.id.desc()).limit(10)
        rows = (await session.execute(query)).scalars().all()
        runs = [(r.id, r.name, r.mode, r.status, r.chat_id) for r in rows]
    for rid, name, mode, status, run_chat in sorted(runs, key=lambda r: (r[4] != chat_id, -r[0]))[:6]:
        if status in ("queued", "planning", "generating", "validating", "packaging", "paused"):
            continue
        if not RUN_MANAGER.project_dir(rid).is_dir():
            continue
        where = "bu sohbette" if chat_id is not None and run_chat == chat_id else "son çalıştırma"
        kind = "güncellenen proje" if mode == "edit" else "üretilen proje"
        sources.append({"id": f"run:{rid}", "label": f"Ajan #{rid} {kind}: {name} ({where}, {status})",
                        "name": github_ops.suggest_repo_name(name or f"proje-{rid}")})
    sources.append({"id": "app", "label": "CodeAgent uygulamasının kendisi (bu klasör; .venv, node_modules, veriler hariç)",
                    "name": "codeagent"})
    return sources


def _source_path(source: str) -> Tuple[Path, bool]:
    """Kaynak kimliğini klasöre çevirir.

    Args:
        source: `upload:<id>` | `run:<id>` | `app`.

    Returns:
        Tuple[Path, bool]: (klasör, uygulama modu mu).

    Raises:
        github_ops.GitHubOpError: Kaynak geçersizse.
    """
    source = (source or "").strip()
    if source == "app":
        return github_ops.APP_ROOT, True
    kind, _, ident = source.partition(":")
    if kind == "upload":
        try:
            folder = upload_store.upload_dir(ident) / "files"
        except upload_store.UploadError as exc:
            raise github_ops.GitHubOpError(f"Yükleme bulunamadı: {ident}") from exc
        if not folder.is_dir():
            raise github_ops.GitHubOpError(f"Yükleme bulunamadı: {ident}")
        return github_ops.single_root(folder), False
    if kind == "run" and ident.isdigit():
        folder = RUN_MANAGER.project_dir(int(ident))
        if not folder.is_dir():
            raise github_ops.GitHubOpError(f"Çalıştırma #{ident} için proje dosyası yok.")
        return folder, False
    raise github_ops.GitHubOpError(f"Geçersiz kaynak: {source!r} (upload:<id>, run:<id> veya app olmalı).")


async def _run_github_tool(name: str, args: Dict[str, Any], token: str,
                           sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Model tarafından çağrılan GitHub hazır işlemini yürütür.

    Args:
        name: Araç adı (`github_ops__...`).
        args: Argümanlar.
        token: GitHub belirteci.
        sources: Bu sohbetteki yüklenebilir kaynaklar.

    Returns:
        Dict[str, Any]: `{result, is_error}`.
    """
    op = name[len(github_ops.TOOL_PREFIX):]
    try:
        ops = github_ops.GitHubOps(token)
        if op == "push_project":
            source = str(args.get("source") or "").strip()
            if not source or source == "auto":
                source = sources[0]["id"] if sources else "app"
            if source not in {s["id"] for s in sources} and source != "app":
                raise github_ops.GitHubOpError(
                    f"Bilinmeyen kaynak {source!r}. Seçenekler: {', '.join(s['id'] for s in sources)}")
            root, app_mode = _source_path(source)
            repo = str(args.get("repo") or "").strip() or next(
                (s["name"] for s in sources if s["id"] == source), "codeagent-proje")
            mode = str(args.get("mode") or "merge").strip().lower()
            result = await ops.push_project(root, repo, bool(args.get("private", True)), str(args.get("message") or ""),
                                            str(args.get("branch") or ""), app_mode, mode=mode,
                                            confirm_delete=mode == "mirror" and args.get("confirm_delete") is True)
            data: Dict[str, Any] = result.to_dict()
        elif op == "create_repo":
            data = await ops.create_repo(str(args.get("name") or ""), bool(args.get("private", True)),
                                         str(args.get("description") or ""))
        elif op == "list_repos":
            data = await ops.list_repos(int(args.get("limit") or 30))
        elif op == "create_issue":
            data = await ops.create_issue(str(args.get("repo") or ""), str(args.get("title") or ""),
                                          str(args.get("body") or ""))
        elif op == "search_repos":
            data = await ops.search_repos(str(args.get("query") or ""), int(args.get("limit") or 10))
        elif op == "get_file":
            data = await ops.get_file(str(args.get("repo") or ""), str(args.get("path") or ""), str(args.get("ref") or ""))
        else:
            raise github_ops.GitHubOpError(f"Bilinmeyen GitHub işlemi: {op}")
        return {"result": json.dumps(data, ensure_ascii=False), "is_error": False}
    except github_ops.GitHubOpError as exc:
        return {"result": f"GitHub işlemi başarısız: {exc}", "is_error": True}
    except Exception as exc:  # beklenmeyen hata modele açıklanır, akış kopmaz
        logger.exception("GitHub operation error")
        return {"result": f"GitHub işlemi beklenmeyen hata: {exc.__class__.__name__}: {exc}", "is_error": True}


@app.get("/api/github/sources")
async def github_sources_endpoint(chat_id: Optional[int] = None) -> Dict[str, Any]:
    """Arayüzdeki "GitHub'a yükle" penceresi için yüklenebilir kaynaklar.

    Args:
        chat_id: Etkin sohbet (yüklemeleri de listelemek için).

    Returns:
        Dict[str, Any]: `{sources: [{id, label, name}]}`.
    """
    upload_ids: List[str] = []
    if chat_id is not None:
        async with session_scope() as session:
            rows = (await session.execute(select(Message.upload_ids).where(Message.chat_id == chat_id)
                                          .order_by(Message.id.desc()))).scalars().all()
        for ids in rows:
            for uid in ids or []:
                if uid not in upload_ids and _valid_upload(uid):
                    upload_ids.append(uid)
    return {"sources": await _github_sources(chat_id, upload_ids[:5])}


class GitHubPushIn(BaseModel):
    """Arayüzden GitHub'a yükleme isteği."""

    source: str = Field(..., max_length=80)
    repo: str = Field(..., min_length=1, max_length=150)
    private: bool = True
    message: str = Field("", max_length=500)
    branch: str = Field("", max_length=100)
    mode: Literal["merge", "mirror"] = "merge"
    confirm_delete: bool = False


@app.post("/api/github/push")
async def github_push(body: GitHubPushIn) -> Dict[str, Any]:
    """Seçilen kaynağı GitHub'a yükler (yapay zekâ kullanılmaz; doğrudan hazır işlem).

    Args:
        body: Kaynak, depo, gizlilik, mesaj, dal, mod (merge | mirror), silme onayı.

    Returns:
        Dict[str, Any]: `{repo, url, branch, commit, uploaded_files, skipped, mode, removed, kept_count, ...}`.
        Eşitleme onaysız dosya silecekse hiçbir şey yazılmaz ve `{confirm_required: true, removed, ...}` döner.
    """
    token = str((await get_all_settings()).get("github_token") or "")
    try:
        root, app_mode = _source_path(body.source)
        result = await github_ops.GitHubOps(token).push_project(root, body.repo, body.private, body.message,
                                                                body.branch, app_mode, mode=body.mode,
                                                                confirm_delete=body.confirm_delete)
    except github_ops.GitHubConfirmRequired as exc:
        return exc.to_dict()
    except github_ops.GitHubOpError as exc:
        raise HTTPException(400, str(exc)) from exc
    return result.to_dict()


@app.get("/api/github/status")
async def github_status() -> Dict[str, Any]:
    """GitHub bağlantı durumu. İlk çağrıda belirteç bir kez doğrulanır, sonra önbellekten döner.

    Returns:
        Dict[str, Any]: `{connected, token_set, token_masked, user, api_ok, mcp_*, checked_at, message}`.
    """
    token = str((await get_all_settings()).get("github_token") or "")
    if token and "checked_at" not in _GITHUB_STATE:
        await _check_github_api(token)
    return await _github_payload(token)


@app.post("/api/github/test")
async def github_test() -> Dict[str, Any]:
    """Belirteci yeniden doğrular ve GitHub MCP sunucusunu güncel belirteçle yeniden bağlar ("Yeniden bağlan").

    Returns:
        Dict[str, Any]: `github_status` biçimi.
    """
    token = str((await get_all_settings()).get("github_token") or "")
    MCP_MANAGER.github_token = token
    await _check_github_api(token)
    await _restart_github_servers()
    for _ in range(20):  # MCP sunucusunun ayağa kalkmasını kısa süre bekle
        state = await _github_mcp_state()
        if not state["mcp_enabled"] or state["mcp_running"] or state["mcp_error"]:
            break
        await asyncio.sleep(0.5)
    return await _github_payload(token)


@app.post("/api/settings/test-email")
async def test_email() -> Dict[str, Any]:
    """Kayıtlı SMTP ayarlarıyla test e-postası gönderir.

    Returns:
        Dict[str, Any]: `{ok, message}`.
    """
    try:
        notifier = Notifier(SmtpConfig.from_settings(await get_all_settings()))
        return {"ok": True, "message": await notifier.send_test()}
    except NotifierError as exc:
        return {"ok": False, "message": str(exc)}


# ---------------------------------------------------------------------------
# Stiller
# ---------------------------------------------------------------------------

class StyleIn(BaseModel):
    """Stil oluşturma/güncelleme gövdesi."""

    name: Optional[str] = Field(None, max_length=128)
    description: Optional[str] = None
    prompt: Optional[str] = None


@app.get("/api/styles")
async def list_styles() -> List[Dict[str, Any]]:
    """Tüm stilleri döndürür (yerleşikler önce).

    Returns:
        List[Dict[str, Any]]: `Style[]`.
    """
    async with session_scope() as session:
        rows = (await session.execute(select(Style).order_by(Style.is_builtin.desc(), Style.id))).scalars().all()
        return [style_to_dict(s) for s in rows]


@app.post("/api/styles")
async def create_style(body: StyleIn) -> Dict[str, Any]:
    """Özel stil oluşturur.

    Args:
        body: Ad, açıklama ve talimat.

    Returns:
        Dict[str, Any]: `Style`.
    """
    if not body.name or not body.name.strip() or not (body.prompt or "").strip():
        raise HTTPException(400, "Stil adı ve talimatı zorunludur.")
    async with session_scope() as session:
        if (await session.execute(select(Style).where(Style.name == body.name.strip()))).scalar_one_or_none():
            raise HTTPException(409, "Bu adda bir stil zaten var.")
        style = Style(name=body.name.strip(), description=body.description or "", prompt=body.prompt or "")
        session.add(style)
        await session.flush()
        return style_to_dict(style)


@app.put("/api/styles/{style_id}")
async def update_style(style_id: int, body: StyleIn) -> Dict[str, Any]:
    """Özel stili günceller (yerleşikler değiştirilemez).

    Args:
        style_id: Stil kimliği.
        body: Yeni alanlar.

    Returns:
        Dict[str, Any]: `Style`.
    """
    async with session_scope() as session:
        style = await session.get(Style, style_id)
        if style is None:
            raise HTTPException(404, "Stil bulunamadı.")
        if style.is_builtin:
            raise HTTPException(400, "Yerleşik stiller düzenlenemez.")
        if body.name is not None and body.name.strip():
            style.name = body.name.strip()
        if body.description is not None:
            style.description = body.description
        if body.prompt is not None:
            style.prompt = body.prompt
        return style_to_dict(style)


@app.delete("/api/styles/{style_id}")
async def delete_style(style_id: int) -> Dict[str, Any]:
    """Özel stili siler.

    Args:
        style_id: Stil kimliği.

    Returns:
        Dict[str, Any]: `{ok}`.
    """
    async with session_scope() as session:
        style = await session.get(Style, style_id)
        if style is None:
            raise HTTPException(404, "Stil bulunamadı.")
        if style.is_builtin:
            raise HTTPException(400, "Yerleşik stiller silinemez.")
        await session.delete(style)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Projeler ve RAG
# ---------------------------------------------------------------------------

class ProjectIn(BaseModel):
    """Proje oluşturma/güncelleme gövdesi."""

    name: Optional[str] = Field(None, max_length=256)
    description: Optional[str] = None
    custom_instructions: Optional[str] = None


async def _project_file_count(session: Any, project_id: int) -> int:
    """Projedeki dosya sayısını döndürür.

    Args:
        session: Oturum.
        project_id: Proje kimliği.

    Returns:
        int: Sayı.
    """
    return int((await session.execute(select(func.count(ProjectFile.id)).where(ProjectFile.project_id == project_id))).scalar() or 0)


@app.get("/api/projects")
async def list_projects() -> List[Dict[str, Any]]:
    """Projeleri döndürür.

    Returns:
        List[Dict[str, Any]]: `Project[]`.
    """
    async with session_scope() as session:
        rows = (await session.execute(select(Project).order_by(Project.updated_at.desc()))).scalars().all()
        return [project_to_dict(p, await _project_file_count(session, p.id)) for p in rows]


@app.post("/api/projects")
async def create_project(body: ProjectIn) -> Dict[str, Any]:
    """Proje oluşturur.

    Args:
        body: Proje alanları.

    Returns:
        Dict[str, Any]: `Project`.
    """
    if not body.name or not body.name.strip():
        raise HTTPException(400, "Proje adı zorunludur.")
    async with session_scope() as session:
        project = Project(name=body.name.strip(), description=body.description or "",
                          custom_instructions=body.custom_instructions or "")
        session.add(project)
        await session.flush()
        return project_to_dict(project, 0)


@app.put("/api/projects/{project_id}")
async def update_project(project_id: int, body: ProjectIn) -> Dict[str, Any]:
    """Projeyi günceller.

    Args:
        project_id: Proje kimliği.
        body: Yeni alanlar.

    Returns:
        Dict[str, Any]: `Project`.
    """
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            raise HTTPException(404, "Proje bulunamadı.")
        if body.name is not None and body.name.strip():
            project.name = body.name.strip()
        if body.description is not None:
            project.description = body.description
        if body.custom_instructions is not None:
            project.custom_instructions = body.custom_instructions
        project.updated_at = utcnow()
        return project_to_dict(project, await _project_file_count(session, project_id))


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: int) -> Dict[str, Any]:
    """Projeyi, dosyalarını ve vektör koleksiyonunu siler.

    Args:
        project_id: Proje kimliği.

    Returns:
        Dict[str, Any]: `{ok}`.
    """
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            raise HTTPException(404, "Proje bulunamadı.")
        files = (await session.execute(select(ProjectFile).where(ProjectFile.project_id == project_id))).scalars().all()
        for record in files:
            Path(record.stored_path).unlink(missing_ok=True)
        await session.execute(delete(ProjectFile).where(ProjectFile.project_id == project_id))
        chats = (await session.execute(select(Chat).where(Chat.project_id == project_id))).scalars().all()
        for chat in chats:
            chat.project_id = None
        await session.delete(project)
    await asyncio.to_thread(KNOWLEDGE_BASE.delete_project, project_id)
    return {"ok": True}


@app.get("/api/projects/{project_id}/files")
async def list_project_files(project_id: int) -> List[Dict[str, Any]]:
    """Projenin bilgi tabanı dosyalarını döndürür.

    Args:
        project_id: Proje kimliği.

    Returns:
        List[Dict[str, Any]]: `ProjectFile[]`.
    """
    async with session_scope() as session:
        rows = (await session.execute(select(ProjectFile).where(ProjectFile.project_id == project_id)
                                      .order_by(ProjectFile.created_at.desc()))).scalars().all()
        return [project_file_to_dict(r) for r in rows]


@app.post("/api/projects/{project_id}/files")
async def upload_project_file(project_id: int, file: UploadFile = File(...)) -> Dict[str, Any]:
    """Dosyayı projeye yükler, metnini çıkarır ve ChromaDB'ye indeksler.

    Args:
        project_id: Proje kimliği.
        file: Dosya (metin/kod, PDF, DOCX, ZIP, görsel).

    Returns:
        Dict[str, Any]: `ProjectFile`.
    """
    filename = Path((file.filename or "dosya").replace("\\", "/")).name or "dosya"
    async with session_scope() as session:
        if await session.get(Project, project_id) is None:
            raise HTTPException(404, "Proje bulunamadı.")
        record = ProjectFile(project_id=project_id, filename=filename, stored_path="",
                             mime_type=file.content_type or "application/octet-stream", size_bytes=0)
        session.add(record)
        await session.flush()
        record_id = record.id
    safe_name = re.sub(r"[^\w.-]+", "_", filename)
    target = UPLOAD_DIR / str(project_id) / f"{record_id}_{safe_name}"
    try:
        size = await stream_upload_to_disk(file, target, MAX_UPLOAD_BYTES)
    except ParseError:
        async with session_scope() as session:
            orphan = await session.get(ProjectFile, record_id)
            if orphan is not None:
                await session.delete(orphan)
        raise
    async with session_scope() as session:
        record = await session.get(ProjectFile, record_id)
        if record is not None:
            record.stored_path, record.size_bytes = str(target), size
    status, error, chunks, tokens = "ready", None, 0, 0
    try:
        result = await asyncio.to_thread(extract_text_from_path, target, filename)
        text = result.text
        tokens = count_tokens(text)
        if not text.strip():
            raise FileProcessingError("Dosyadan metin çıkarılamadı (boş).")
        chunks = await asyncio.to_thread(KNOWLEDGE_BASE.add_document, project_id, record_id, filename, text)
        if result.warnings:
            error = "; ".join(result.warnings)[:1000]
    except FileProcessingError as exc:
        status, error = "error", str(exc)
    async with session_scope() as session:
        record = await session.get(ProjectFile, record_id)
        if record is None:
            raise HTTPException(500, "Dosya kaydı kayboldu.")
        record.status, record.error, record.chunk_count, record.token_count = status, error, chunks, tokens
        project = await session.get(Project, project_id)
        if project:
            project.updated_at = utcnow()
        return project_file_to_dict(record)


@app.delete("/api/projects/{project_id}/files/{file_id}")
async def delete_project_file(project_id: int, file_id: int) -> Dict[str, Any]:
    """Bilgi tabanından dosyayı siler.

    Args:
        project_id: Proje kimliği.
        file_id: Dosya kimliği.

    Returns:
        Dict[str, Any]: `{ok}`.
    """
    async with session_scope() as session:
        record = await session.get(ProjectFile, file_id)
        if record is None or record.project_id != project_id:
            raise HTTPException(404, "Dosya bulunamadı.")
        if record.stored_path:
            Path(record.stored_path).unlink(missing_ok=True)
        await session.delete(record)
    await asyncio.to_thread(KNOWLEDGE_BASE.delete_file, project_id, file_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Sohbetler
# ---------------------------------------------------------------------------

class ChatIn(BaseModel):
    """Sohbet oluşturma/güncelleme gövdesi."""

    title: Optional[str] = Field(None, max_length=512)
    project_id: Optional[int] = None
    style_id: Optional[int] = None
    active_leaf_id: Optional[int] = None


@app.get("/api/chats")
async def list_chats(project_id: Optional[int] = Query(None)) -> List[Dict[str, Any]]:
    """Sohbetleri son güncellenene göre listeler.

    Args:
        project_id: Verilirse yalnızca o projenin sohbetleri.

    Returns:
        List[Dict[str, Any]]: `Chat[]`.
    """
    async with session_scope() as session:
        stmt = select(Chat).order_by(Chat.updated_at.desc()).limit(300)
        if project_id is not None:
            stmt = stmt.where(Chat.project_id == project_id)
        return [chat_to_dict(c) for c in (await session.execute(stmt)).scalars().all()]


@app.post("/api/chats")
async def create_chat(body: ChatIn) -> Dict[str, Any]:
    """Yeni sohbet oluşturur.

    Args:
        body: Başlık, proje ve stil.

    Returns:
        Dict[str, Any]: `Chat`.
    """
    async with session_scope() as session:
        chat = Chat(title=(body.title or "Yeni Sohbet").strip() or "Yeni Sohbet", project_id=body.project_id,
                    style_id=body.style_id)
        session.add(chat)
        await session.flush()
        return chat_to_dict(chat)


@app.put("/api/chats/{chat_id}")
async def update_chat(chat_id: int, body: ChatIn) -> Dict[str, Any]:
    """Sohbeti günceller (başlık, proje, stil veya aktif dal ucu).

    Args:
        chat_id: Sohbet kimliği.
        body: Alanlar (gönderilen alanlar uygulanır; proje/stil için null kaldırır).

    Returns:
        Dict[str, Any]: `Chat`.
    """
    fields = body.model_dump(exclude_unset=True)
    async with session_scope() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "Sohbet bulunamadı.")
        if fields.get("title"):
            chat.title = str(fields["title"]).strip()[:512]
        if "project_id" in fields:
            chat.project_id = fields["project_id"]
        if "style_id" in fields:
            chat.style_id = fields["style_id"]
        if "active_leaf_id" in fields and fields["active_leaf_id"] is not None:
            msg = await session.get(Message, fields["active_leaf_id"])
            if msg is None or msg.chat_id != chat_id:
                raise HTTPException(400, "Geçersiz mesaj kimliği.")
            chat.active_leaf_id = msg.id
        return chat_to_dict(chat)


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: int) -> Dict[str, Any]:
    """Sohbeti ve tüm mesajlarını siler.

    Args:
        chat_id: Sohbet kimliği.

    Returns:
        Dict[str, Any]: `{ok}`.
    """
    async with session_scope() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "Sohbet bulunamadı.")
        await session.execute(delete(Message).where(Message.chat_id == chat_id))
        await session.delete(chat)
    return {"ok": True}


@app.get("/api/chats/{chat_id}/messages")
async def get_messages(chat_id: int) -> Dict[str, Any]:
    """Sohbetin tüm mesaj ağacını düz liste olarak döndürür.

    Args:
        chat_id: Sohbet kimliği.

    Returns:
        Dict[str, Any]: `{chat, messages}`.
    """
    async with session_scope() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "Sohbet bulunamadı.")
        rows = (await session.execute(select(Message).where(Message.chat_id == chat_id).order_by(Message.id))).scalars().all()
        return {"chat": chat_to_dict(chat), "messages": [message_to_dict(m) for m in rows]}


@app.post("/api/chats/{chat_id}/attachments")
async def chat_attachment(chat_id: int, file: UploadFile = File(...)) -> Dict[str, Any]:
    """Geriye uyumluluk: dosyayı `workspace/uploads/` altına kaydeder ve yalnızca ilk parçayı döndürür.

    Yeni istemciler `POST /api/uploads` kullanmalıdır.

    Args:
        chat_id: Sohbet kimliği (kullanılmaz; uyumluluk için).
        file: Dosya.

    Returns:
        Dict[str, Any]: `UploadInfo` + `{filename, text, token_count, truncated}`.
    """
    info = await upload_store.create_upload(file, file.filename or "dosya")
    text, _ = await asyncio.to_thread(upload_store.build_attachment_context, [info["upload_id"]], "",
                                      upload_store.MAX_ATTACH_CHARS)
    return {**info, "filename": info["name"], "text": text, "token_count": count_tokens(text), "truncated": True,
            "chat_id": chat_id}


# ---------------------------------------------------------------------------
# Disk yüklemeleri (workspace/uploads) — Index-First bağlam
# ---------------------------------------------------------------------------

@app.post("/api/uploads")
async def create_upload_endpoint(file: UploadFile = File(...)) -> Dict[str, Any]:
    """Dosyayı/ZIP'i diske akıtır, güvenle çıkarır ve indeksler. İçerik isteme eklenmez.

    Args:
        file: Dosya (en fazla MAX_UPLOAD_SIZE_MB).

    Returns:
        Dict[str, Any]: `UploadInfo` + `manifest` (kompakt ağaç metni).
    """
    info = await upload_store.create_upload(file, file.filename or "dosya")
    # Ajan modunda isteme eklenen metin: manifest + bütçeye sığan dosya içerikleri.
    context, _ = await asyncio.to_thread(upload_store.build_attachment_context, [info["upload_id"]], "",
                                         upload_store.MAX_ATTACH_CHARS)
    return {**info, "manifest": context}


@app.get("/api/uploads")
async def list_uploads_endpoint() -> Dict[str, Any]:
    """`workspace/uploads/` altındaki tüm yüklemeleri disk boyutlarıyla listeler.

    Returns:
        Dict[str, Any]: `{items, count, total_size, total_files, root}`.
    """
    return await asyncio.to_thread(upload_store.list_uploads)


@app.delete("/api/uploads")
async def clear_uploads_endpoint() -> Dict[str, Any]:
    """Tüm geçici yüklemeleri siler.

    Returns:
        Dict[str, Any]: `{ok, deleted, freed_bytes}`.
    """
    deleted, freed = await asyncio.to_thread(upload_store.delete_all_uploads)
    return {"ok": True, "deleted": deleted, "freed_bytes": freed}


@app.get("/api/uploads/{upload_id}")
async def get_upload_endpoint(upload_id: str) -> Dict[str, Any]:
    """Yüklemenin özetini ve dosya indeksini döndürür.

    Args:
        upload_id: Kimlik.

    Returns:
        Dict[str, Any]: `UploadInfo` + `files`.
    """
    meta = await asyncio.to_thread(upload_store.load_meta, upload_id)
    return {**upload_store.summarize_upload(meta, upload_store.upload_dir(upload_id)), "files": meta.get("files", [])}


@app.delete("/api/uploads/{upload_id}")
async def delete_upload_endpoint(upload_id: str) -> Dict[str, Any]:
    """Tek bir yükleme klasörünü diskten siler (yalnızca workspace/uploads içinde).

    Args:
        upload_id: Kimlik.

    Returns:
        Dict[str, Any]: `{ok, freed_bytes}`.
    """
    freed = await asyncio.to_thread(upload_store.delete_upload, upload_id)
    return {"ok": True, "freed_bytes": freed}


@app.get("/api/uploads/{upload_id}/file")
@app.get("/api/upload/{upload_id}/file", include_in_schema=False)
async def read_upload_file(upload_id: str, path: str = Query(..., min_length=1), start_line: int = Query(1, ge=1),
                           end_line: Optional[int] = Query(None, ge=1)) -> Dict[str, Any]:
    """Yüklenen bir dosyayı satır parçası olarak okur (varsayılan 200, en fazla 400 satır).

    Args:
        upload_id: Kimlik.
        path: Göreli yol.
        start_line: Başlangıç satırı.
        end_line: Bitiş satırı.

    Returns:
        Dict[str, Any]: `{path, start_line, end_line, total_lines, content, truncated, next_start}`.
    """
    res = await asyncio.to_thread(upload_store.read_file, upload_id, path, start_line, end_line)
    return res.__dict__


@app.get("/api/uploads/{upload_id}/search")
@app.get("/api/upload/{upload_id}/search", include_in_schema=False)
async def search_upload(upload_id: str, q: str = Query(..., min_length=1), regex: bool = False,
                        path: str = "", limit: int = Query(50, ge=1, le=500)) -> Dict[str, Any]:
    """Yüklemedeki dosyalarda metin arar.

    Args:
        upload_id: Kimlik.
        q: Sorgu.
        regex: Düzenli ifade mi.
        path: Yol filtresi.
        limit: Azami sonuç.

    Returns:
        Dict[str, Any]: `{query, results, truncated, files_searched}`.
    """
    return await asyncio.to_thread(upload_store.search, upload_id, q, limit, regex, path)


def _secret_check(settings: Dict[str, Any], text: str, action: Optional[str]) -> str:
    """Gönderilecek metni gizli bilgilere karşı denetler.

    Koruma açıksa ve karar verilmemişse engelleyici bulguda 409 döner; istemci Onayla / Maskele / İptal
    seçeneklerini gösterip isteği `security_action` ile yeniden gönderir.

    Args:
        settings: Etkin ayarlar.
        text: Metin.
        action: `approve` | `redact` | None.

    Returns:
        str: Gönderilecek metin (maskelenmiş olabilir).

    Raises:
        HTTPException: 409 — kullanıcı kararı gerekiyor.
    """
    if action == "redact":
        return security_guard.sanitize_text(text)
    if action == "approve" or settings.get("secret_guard") == "off" or not text:
        return text
    result = security_guard.scan_text(text, include_info=True)
    if result["blocking"]:
        raise HTTPException(409, {"code": "secret_detected",
                                  "message": "Mesajda gizli bilgi (API anahtarı, belirteç, parola vb.) olabilir.",
                                  "findings": result["findings"]})
    return text


GITHUB_REUSE_NOTE = (
    "\n\nGitHub araçların var: gerektiğinde herkese açık açık kaynak depolarda arama yapıp kod inceleyebilirsin. "
    "Açık kaynak koddan yararlanırsan kaynağı belirt: depo adresi + lisans adını ilgili koda yorum satırı olarak veya "
    "README'ye 'Kaynaklar / Attribution' notu olarak ekle; lisansı uyumsuz (ör. lisanssız) kodu birebir kopyalama. "
    "Depoda değişiklik yapan araçları (issue/PR/push/dosya yazma) yalnızca kullanıcı açıkça isterse kullan."
)


class SecurityScanIn(BaseModel):
    """Gizli bilgi taraması gövdesi."""

    text: str = Field("", max_length=2_000_000)


@app.post("/api/security/scan")
async def security_scan(body: SecurityScanIn) -> Dict[str, Any]:
    """Metni gizli bilgilere karşı tarar ve maskelenmiş halini döndürür (istemci tarafı ön kontrol).

    Args:
        body: `{text}`.

    Returns:
        Dict[str, Any]: `{blocking, findings, sanitized, enabled}`.
    """
    settings = await get_all_settings()
    enabled = settings.get("secret_guard") != "off"
    result = security_guard.scan_text(body.text) if enabled else {"blocking": False, "findings": []}
    return {**result, "enabled": enabled,
            "sanitized": security_guard.sanitize_text(body.text) if result["blocking"] else body.text}


class Attachment(BaseModel):
    """İstemcide işlenmiş ek."""

    filename: str
    text: str


class ChatStreamRequest(BaseModel):
    """Sohbet akışı isteği."""

    content: str = ""
    parent_id: Optional[int] = None
    regenerate_from: Optional[int] = None
    temperature: Optional[float] = Field(None, ge=0, le=2)
    style_id: Optional[int] = None
    use_tools: bool = True
    security_action: Optional[Literal["approve", "redact"]] = None
    upload_ids: List[str] = Field(default_factory=list)
    attachments: List[Attachment] = Field(default_factory=list)


_ARTIFACT_RE = re.compile(r"<artifact\s+([^>]*)>\s*(.*?)\s*</artifact>", re.DOTALL | re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_FENCE_RE = re.compile(r"```(html|svg|jsx|tsx|react)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_artifacts(content: str) -> List[Dict[str, Any]]:
    """Yanıttaki `<artifact>` etiketlerini (yoksa tam HTML/SVG/React kod bloklarını) çıkarır.

    Args:
        content: Asistan yanıtı.

    Returns:
        List[Dict[str, Any]]: `{key, type, title, content}` listesi.
    """
    found: List[Dict[str, Any]] = []
    try:
        for match in _ARTIFACT_RE.finditer(content):
            attrs = dict(_ATTR_RE.findall(match.group(1)))
            body = match.group(2).strip()
            fenced = re.match(r"^```[\w-]*\n(.*)\n```$", body, re.DOTALL)
            if fenced:
                body = fenced.group(1)
            a_type = attrs.get("type", "html").lower()
            if a_type not in ("html", "react", "svg"):
                a_type = "html"
            found.append({"key": attrs.get("key") or attrs.get("identifier") or f"artifact-{len(found) + 1}",
                          "type": a_type, "title": attrs.get("title") or "Artifact", "content": body})
        if not found:
            for match in _FENCE_RE.finditer(content):
                lang, body = match.group(1).lower(), match.group(2).strip()
                if lang == "html" and re.search(r"<(html|body|!doctype)", body, re.IGNORECASE):
                    found.append({"key": f"html-{len(found) + 1}", "type": "html", "title": "HTML sayfası", "content": body})
                elif lang == "svg" or body.startswith("<svg"):
                    found.append({"key": f"svg-{len(found) + 1}", "type": "svg", "title": "SVG", "content": body})
                elif lang in ("jsx", "tsx", "react") and "export default" in body:
                    found.append({"key": f"react-{len(found) + 1}", "type": "react", "title": "React bileşeni", "content": body})
    except Exception as exc:
        logger.error("Artifact extraction error: %s", exc)
    return found


ERROR_PREFIX = "⚠️ "


def _clean_history(history: List[Message]) -> List[Dict[str, Any]]:
    """Modele gönderilecek geçmişi hazırlar; başarısız turları (hata mesajı + ona yol açan soru) çıkarır.

    Hata metinleri asistanın cevabı gibi modele geri gönderilirse model onları taklit edip isteği
    reddediyormuş gibi davranabilir. Son kullanıcı mesajı her zaman korunur.

    Args:
        history: Kökten uca mesajlar.

    Returns:
        List[Dict[str, Any]]: `{role, content}` listesi.
    """
    out: List[Dict[str, Any]] = []
    try:
        for m in history:
            if m.role not in ("user", "assistant"):
                continue
            if m.role == "assistant" and (m.content or "").startswith(ERROR_PREFIX):
                if out and out[-1]["role"] == "user":
                    out.pop()
                continue
            if m.role == "user" and out and out[-1]["role"] == "user":
                out.pop()  # yanıtsız kalmış önceki kullanıcı mesajı: rolleri dönüşümlü tut
            out.append({"role": m.role, "content": m.content})
    except Exception as exc:
        logger.error("Could not clean history: %s", exc)
        return [{"role": m.role, "content": m.content} for m in history if m.role in ("user", "assistant")]
    return out


def _valid_upload(upload_id: str) -> bool:
    """Yükleme kimliğinin geçerli ve diskte mevcut olup olmadığını söyler.

    Args:
        upload_id: Kimlik.

    Returns:
        bool: Geçerliyse True.
    """
    try:
        return (upload_store.upload_dir(upload_id) / "meta.json").is_file()
    except upload_store.UploadError:
        return False


async def _branch_history(session: Any, tip_id: Optional[int]) -> List[Message]:
    """Uçtan köke dalı izleyerek kronolojik mesaj listesi döndürür.

    Args:
        session: Oturum.
        tip_id: Dal ucu.

    Returns:
        List[Message]: Kökten uca mesajlar.
    """
    chain: List[Message] = []
    current = tip_id
    guard = 0
    while current is not None and guard < 2000:
        msg = await session.get(Message, current)
        if msg is None:
            break
        chain.append(msg)
        current = msg.parent_id
        guard += 1
    chain.reverse()
    return chain


@app.post("/api/chats/{chat_id}/stream")
async def chat_stream(chat_id: int, req: ChatStreamRequest) -> StreamingResponse:
    """Kullanıcı mesajını kaydeder ve asistan yanıtını SSE olarak akıtır.

    Düzenleme = aynı `parent_id` ile yeni kullanıcı mesajı (kardeş dal);
    yeniden üretme = `regenerate_from` ile aynı kullanıcı mesajına yeni asistan yanıtı.

    Args:
        chat_id: Sohbet kimliği.
        req: İstek gövdesi.

    Returns:
        StreamingResponse: `text/event-stream`.
    """
    settings = await get_all_settings()
    upload_store.REDACT_SECRETS = settings.get("secret_guard") != "off"
    if req.regenerate_from is None:
        req.content = _secret_check(settings, req.content, req.security_action)
    async with session_scope() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "Sohbet bulunamadı.")
        user_payload: Optional[Dict[str, Any]] = None
        if req.regenerate_from is not None:
            user_msg = await session.get(Message, req.regenerate_from)
            if user_msg is None or user_msg.chat_id != chat_id or user_msg.role != "user":
                raise HTTPException(400, "Yeniden üretim için geçerli bir kullanıcı mesajı gerekli.")
        else:
            if not req.content.strip() and not req.attachments and not req.upload_ids:
                raise HTTPException(400, "Mesaj boş olamaz.")
            if req.parent_id is not None:
                parent = await session.get(Message, req.parent_id)
                if parent is None or parent.chat_id != chat_id:
                    raise HTTPException(400, "Geçersiz ebeveyn mesaj.")
            stored = req.content
            new_ids = [u for u in dict.fromkeys(req.upload_ids) if _valid_upload(u)]
            names = []
            for uid in new_ids:
                try:
                    names.append(upload_store.load_meta(uid)["name"])
                except upload_store.UploadError:
                    continue
            labels = [f"📎 {n}" for n in names] + [f"📎 {a.filename}" for a in req.attachments]
            if labels:
                stored += "\n\n" + "\n".join(labels)
            user_msg = Message(chat_id=chat_id, parent_id=req.parent_id, role="user", content=stored,
                               upload_ids=new_ids)
            session.add(user_msg)
            await session.flush()
            user_payload = message_to_dict(user_msg)
            if chat.title in ("", "Yeni Sohbet"):
                chat.title = (req.content.strip().splitlines() or ["Yeni Sohbet"])[0][:60] or "Yeni Sohbet"
        chat.active_leaf_id = user_msg.id
        chat.updated_at = utcnow()
        user_id = user_msg.id
        user_text = user_msg.content
        history = await _branch_history(session, user_id)
        # Dal üzerindeki tüm kullanıcı mesajlarının yüklemeleri (en yeniden eskiye, en fazla 5)
        active_uploads: List[str] = []
        for m in reversed(history):
            for uid in (m.upload_ids or []) if m.role == "user" else []:
                if uid not in active_uploads:
                    active_uploads.append(uid)
        active_uploads = active_uploads[:5]
        style_id = req.style_id if req.style_id is not None else chat.style_id
        style = await session.get(Style, style_id) if style_id else None
        project = await session.get(Project, chat.project_id) if chat.project_id else None
        project_id = project.id if project else None
        project_instructions = project.custom_instructions if project else ""
        prior_artifacts: Dict[str, int] = {}
        for row in (await session.execute(select(Message.artifacts).where(Message.chat_id == chat_id))).scalars().all():
            for art in row or []:
                prior_artifacts[art.get("key", "")] = max(prior_artifacts.get(art.get("key", ""), 0), int(art.get("version", 1)))

    rag_context = ""
    if project_id is not None:
        rag_context = await asyncio.to_thread(KNOWLEDGE_BASE.query, project_id, user_text)
    # Index-First: yalnızca kompakt manifest + bütçe dahilinde küçük parçalar isteme girer.
    active_uploads = [u for u in active_uploads if _valid_upload(u)]
    budget = upload_store.MAX_ATTACH_CHARS
    attachments_text = ""
    if active_uploads:
        attachments_text, upload_notes = await asyncio.to_thread(
            upload_store.build_attachment_context, active_uploads, user_text, budget)
        if upload_notes:
            logger.info("Attachment context notes: %s", upload_notes)
    if req.attachments:
        remaining = max(0, budget - len(attachments_text))
        legacy = "\n\n".join(f"### {a.filename}\n{a.text}" for a in req.attachments)
        if len(legacy) > remaining:
            legacy = legacy[:remaining] + f"\n[KIRPILDI: ekler {len(legacy)} karakter; bütçe {budget} karakter]"
        attachments_text = (attachments_text + "\n\n" + legacy).strip()
    system = build_system_prompt(style.prompt if style else "", project_instructions, rag_context, attachments_text)
    convo = trim_history(_clean_history(history))
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}, *convo]
    tools = MCP_MANAGER.openai_tools() if req.use_tools else []
    gh_token = str(settings.get("github_token") or "")
    gh_sources: List[Dict[str, Any]] = []
    if req.use_tools and gh_token:
        # GitHub hazır işlemleri: aynı işi yapan düşük seviyeli MCP araçları modele gösterilmez.
        tools = [t for t in tools if not (
            is_github_server(MCP_MANAGER.server_for(t["function"]["name"]) or "")
            and t["function"]["name"].split("__", 1)[-1] in github_ops.OVERLAPPING_MCP_TOOLS)]
        gh_sources = await _github_sources(chat_id, active_uploads)
        messages[0]["content"] += github_ops.SYSTEM_NOTE + github_ops.describe_sources(gh_sources)
    if len(tools) > TOOL_SELECTION_THRESHOLD:
        recent_user = " ".join(str(m.get("content") or "") for m in convo if m.get("role") == "user")[-2000:]
        all_count = len(tools)
        tools = select_tools(tools, recent_user)
        logger.info("MCP tool selection: %d tools available, sending %d.", all_count, len(tools))
    if any(MCP_MANAGER.server_for(t["function"]["name"]) and is_github_server(MCP_MANAGER.server_for(t["function"]["name"]))
           for t in tools):
        messages[0]["content"] += GITHUB_REUSE_NOTE
    if active_uploads:
        tools = [*upload_store.WORKSPACE_TOOLS, *tools]
    if req.use_tools and gh_token:
        tools = [*github_ops.TOOLS, *tools]

    async def execute_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Yerleşik çalışma alanı araçlarını veya MCP araçlarını çalıştırır.

        Args:
            name: Araç adı.
            args: Argümanlar.

        Returns:
            Dict[str, Any]: `{result, is_error}`.
        """
        if name.startswith("workspace__"):
            return await asyncio.to_thread(upload_store.execute_tool, name, args, active_uploads)
        if name.startswith(github_ops.TOOL_PREFIX):
            return await _run_github_tool(name, args, gh_token, gh_sources)
        return await MCP_MANAGER.execute(name, args)
    llm = make_client(settings)
    temperature = req.temperature if req.temperature is not None else float(settings["temperature"])

    async def generate() -> AsyncIterator[str]:
        """SSE olaylarını üretir ve sonunda asistan mesajını kaydeder.

        Yields:
            str: SSE çerçeveleri.
        """
        content: List[str] = []
        reasoning: List[str] = []
        tool_calls: Dict[str, Dict[str, Any]] = {}
        usage: Dict[str, int] = {}
        error: Optional[str] = None
        saved = False

        async def save() -> Dict[str, Any]:
            """Asistan mesajını kaydeder.

            Returns:
                Dict[str, Any]: Kaydedilen `Message`.
            """
            text = "".join(content)
            if error and not text:
                text = f"{ERROR_PREFIX}{error}"
            artifacts = extract_artifacts(text)
            for art in artifacts:
                art["version"] = prior_artifacts.get(art["key"], 0) + 1
                prior_artifacts[art["key"]] = art["version"]
            async with session_scope() as session:
                msg = Message(chat_id=chat_id, parent_id=user_id, role="assistant", content=text,
                              reasoning="".join(reasoning), tool_calls=list(tool_calls.values()), artifacts=artifacts,
                              model=settings["model"],
                              prompt_tokens=int(usage.get("prompt_tokens") or count_message_tokens(messages)),
                              completion_tokens=int(usage.get("completion_tokens") or count_tokens(text)))
                session.add(msg)
                await session.flush()
                chat_row = await session.get(Chat, chat_id)
                if chat_row:
                    chat_row.active_leaf_id = msg.id
                    chat_row.updated_at = utcnow()
                return message_to_dict(msg)

        try:
            if user_payload:
                yield sse("user_message", {"message": user_payload})
            yield sse("assistant_start", {"parent_id": user_id})
            yield sse("usage", {"prompt_tokens": 0, "completion_tokens": 0,
                                "context_tokens": count_message_tokens(messages)})
            async for event in llm.chat_with_tools(messages, tools, execute_tool if tools else None,
                                                   temperature=temperature, max_tokens=int(settings["max_tokens"])):
                kind = event["type"]
                if kind == "token":
                    content.append(event["text"])
                    yield sse("token", {"delta": event["text"]})
                elif kind == "reasoning":
                    reasoning.append(event["text"])
                    yield sse("reasoning", {"delta": event["text"]})
                elif kind == "tool_call":
                    server = "workspace" if event["name"].startswith("workspace__") else MCP_MANAGER.server_for(event["name"])
                    tool_calls[event["id"]] = {"id": event["id"], "name": event["name"], "server": server,
                                               "arguments": event["arguments"], "result": None, "is_error": False}
                    yield sse("tool_call", {"id": event["id"], "name": event["name"], "server": server,
                                            "arguments": event["arguments"]})
                elif kind == "tool_result":
                    if event["id"] in tool_calls:
                        tool_calls[event["id"]]["result"] = event["result"][:20000]
                        tool_calls[event["id"]]["is_error"] = event["is_error"]
                    yield sse("tool_result", {"id": event["id"], "result": event["result"][:20000],
                                              "is_error": event["is_error"]})
                elif kind == "usage":
                    usage = {k: int(v) for k, v in (event.get("usage") or {}).items() if isinstance(v, (int, float))}
            final = await save()
            saved = True
            yield sse("usage", {"prompt_tokens": final["prompt_tokens"], "completion_tokens": final["completion_tokens"],
                                "context_tokens": count_message_tokens(messages)})
            yield sse("done", {"message": final})
        except LLMError as exc:
            error = str(exc)
            yield sse("error", {"message": error})
            final = await save()
            saved = True
            yield sse("done", {"message": final})
        except asyncio.CancelledError:
            if not saved and content:
                error = "Yanıt kullanıcı tarafından durduruldu."
                await asyncio.shield(save())
                saved = True
            raise
        except Exception as exc:
            logger.exception("Stream error")
            error = f"Beklenmeyen hata: {exc}"
            yield sse("error", {"message": error})
            if not saved:
                final = await save()
                yield sse("done", {"message": final})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---------------------------------------------------------------------------
# MCP bağlayıcıları
# ---------------------------------------------------------------------------

class McpCreate(BaseModel):
    """MCP yapılandırma gövdesi."""

    config: str


class McpToggle(BaseModel):
    """MCP etkinleştirme gövdesi."""

    enabled: bool


MCP_PRESETS: Dict[str, Dict[str, Any]] = {
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem"], "env": {},
                   "needs_dir": True},
    "desktop-commander": {"command": "npx", "args": ["-y", "@wonderwhy-er/desktop-commander"], "env": {}},
    "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
               "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": ""}},
}


class McpQuickSetupIn(BaseModel):
    """Tek tıkla MCP kurulumu gövdesi."""

    servers: List[Literal["filesystem", "desktop-commander", "github"]] = Field(default_factory=list)
    workspace_dir: Optional[str] = Field(None, max_length=500)


@app.post("/api/mcp/quick-setup")
async def mcp_quick_setup(body: McpQuickSetupIn) -> Dict[str, Any]:
    """Hazır MCP sunucularını (filesystem, desktop-commander, github) ekler/günceller ve başlatır.

    Aynı adlı sunucu varsa yapılandırması güncellenir; GitHub belirteci ayarlardan otomatik eklenir.

    Args:
        body: Seçilen sunucular ve çalışma klasörü.

    Returns:
        Dict[str, Any]: `{servers: McpServer[], warnings: [..]}`.
    """
    warnings: List[str] = []
    workspace = (body.workspace_dir or "").strip().strip('"')
    if workspace:
        wpath = Path(workspace).expanduser()
        if not wpath.is_absolute():
            raise HTTPException(400, "Çalışma klasörü tam yol olmalı (ör. C:\\Projeler).")
        if not wpath.is_dir():
            try:
                wpath.mkdir(parents=True, exist_ok=True)
                warnings.append(f"Klasör oluşturuldu: {wpath}")
            except OSError as exc:
                raise HTTPException(400, f"Çalışma klasörü oluşturulamadı: {exc}") from exc
        workspace = str(wpath)
        await update_settings({"workspace_dir": workspace})
    ids: List[int] = []
    async with session_scope() as session:
        for name in dict.fromkeys(body.servers):
            preset = MCP_PRESETS[name]
            args = list(preset["args"])
            if preset.get("needs_dir"):
                if not workspace:
                    warnings.append("filesystem sunucusu için çalışma klasörü gerekli; atlandı.")
                    continue
                args.append(workspace)
            existing = (await session.execute(select(McpServer).where(McpServer.name == name))).scalar_one_or_none()
            if existing is None:
                existing = McpServer(name=name, command=preset["command"], args=args, env=dict(preset["env"]),
                                     enabled=True)
                session.add(existing)
            else:
                existing.command, existing.args, existing.enabled = preset["command"], args, True
                keep_env = dict(existing.env or {})
                existing.env = {**preset["env"], **{k: v for k, v in keep_env.items() if v}}
            await session.flush()
            ids.append(existing.id)
        configs = [(s.id, s.name, s.command, list(s.args or []), dict(s.env or {}))
                   for s in (await session.execute(select(McpServer).where(McpServer.id.in_(ids)))).scalars().all()]
    if "github" in body.servers and not MCP_MANAGER.github_token:
        warnings.append("GitHub sunucusu eklendi; çalışması için Ayarlar → GitHub bölümüne belirteç girin.")
    for cfg in configs:
        await MCP_MANAGER.start(*cfg)
    async with session_scope() as session:
        rows = (await session.execute(select(McpServer).where(McpServer.id.in_(ids)))).scalars().all()
        servers = [mcp_server_to_dict(s, MCP_MANAGER.runtime(s.id)) for s in rows]
    return {"servers": servers, "warnings": warnings}


@app.get("/api/mcp/servers")
async def list_mcp_servers() -> List[Dict[str, Any]]:
    """MCP sunucularını çalışma durumlarıyla döndürür.

    Returns:
        List[Dict[str, Any]]: `McpServer[]`.
    """
    async with session_scope() as session:
        rows = (await session.execute(select(McpServer).order_by(McpServer.id))).scalars().all()
        return [mcp_server_to_dict(s, MCP_MANAGER.runtime(s.id)) for s in rows]


@app.post("/api/mcp/servers")
async def add_mcp_servers(body: McpCreate) -> List[Dict[str, Any]]:
    """JSON yapılandırmasındaki sunucuları ekler/günceller ve başlatır.

    Args:
        body: `{config}` JSON metni.

    Returns:
        List[Dict[str, Any]]: Eklenen `McpServer[]`.
    """
    try:
        parsed = parse_mcp_config(body.config)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    ids: List[int] = []
    async with session_scope() as session:
        for cfg in parsed:
            existing = (await session.execute(select(McpServer).where(McpServer.name == cfg["name"]))).scalar_one_or_none()
            if existing is None:
                existing = McpServer(name=cfg["name"], command=cfg["command"], args=cfg["args"], env=cfg["env"], enabled=True)
                session.add(existing)
            else:
                existing.command, existing.args, existing.env, existing.enabled = cfg["command"], cfg["args"], cfg["env"], True
            await session.flush()
            ids.append(existing.id)
    for server_id, cfg in zip(ids, parsed):
        await MCP_MANAGER.start(server_id, cfg["name"], cfg["command"], cfg["args"], cfg["env"])
    async with session_scope() as session:
        rows = (await session.execute(select(McpServer).where(McpServer.id.in_(ids)))).scalars().all()
        return [mcp_server_to_dict(s, MCP_MANAGER.runtime(s.id)) for s in rows]


@app.put("/api/mcp/servers/{server_id}")
async def toggle_mcp_server(server_id: int, body: McpToggle) -> Dict[str, Any]:
    """Sunucuyu etkinleştirir (başlatır) veya pasifleştirir (durdurur).

    Args:
        server_id: Sunucu kimliği.
        body: `{enabled}`.

    Returns:
        Dict[str, Any]: `McpServer`.
    """
    async with session_scope() as session:
        server = await session.get(McpServer, server_id)
        if server is None:
            raise HTTPException(404, "MCP sunucusu bulunamadı.")
        server.enabled = body.enabled
        cfg = (server.id, server.name, server.command, list(server.args or []), dict(server.env or {}))
    if body.enabled:
        await MCP_MANAGER.start(*cfg)
    else:
        await MCP_MANAGER.stop(server_id)
    async with session_scope() as session:
        server = await session.get(McpServer, server_id)
        return mcp_server_to_dict(server, MCP_MANAGER.runtime(server_id))  # type: ignore[arg-type]


@app.post("/api/mcp/servers/{server_id}/restart")
async def restart_mcp_server(server_id: int) -> Dict[str, Any]:
    """Sunucuyu yeniden başlatır.

    Args:
        server_id: Sunucu kimliği.

    Returns:
        Dict[str, Any]: `McpServer`.
    """
    async with session_scope() as session:
        server = await session.get(McpServer, server_id)
        if server is None:
            raise HTTPException(404, "MCP sunucusu bulunamadı.")
        server.enabled = True
        cfg = (server.id, server.name, server.command, list(server.args or []), dict(server.env or {}))
        payload_server = server
    await MCP_MANAGER.start(*cfg)
    return mcp_server_to_dict(payload_server, MCP_MANAGER.runtime(server_id))


@app.delete("/api/mcp/servers/{server_id}")
async def delete_mcp_server(server_id: int) -> Dict[str, Any]:
    """Sunucuyu durdurur ve siler.

    Args:
        server_id: Sunucu kimliği.

    Returns:
        Dict[str, Any]: `{ok}`.
    """
    await MCP_MANAGER.stop(server_id)
    async with session_scope() as session:
        server = await session.get(McpServer, server_id)
        if server is None:
            raise HTTPException(404, "MCP sunucusu bulunamadı.")
        await session.delete(server)
    return {"ok": True}


# ---------------------------------------------------------------------------
# PromptRefiner
# ---------------------------------------------------------------------------

class RefineQuestionsIn(BaseModel):
    """Soru üretim gövdesi."""

    prompt: str = Field(..., min_length=1)


class QA(BaseModel):
    """Soru/cevap çifti."""

    question: str
    answer: str = ""


class RefineSpecIn(BaseModel):
    """Spesifikasyon üretim gövdesi."""

    prompt: str = Field(..., min_length=1)
    answers: List[QA] = Field(default_factory=list)
    skipped: bool = False


@app.post("/api/refine/questions")
async def refine_questions(body: RefineQuestionsIn) -> Dict[str, Any]:
    """Belirsiz istek için 2-5 netleştirme sorusu üretir.

    Args:
        body: `{prompt}`.

    Returns:
        Dict[str, Any]: `{needs_clarification, questions, source}`.
    """
    return await generate_questions(make_client(await get_all_settings()), body.prompt)


@app.post("/api/refine/spec")
async def refine_spec(body: RefineSpecIn) -> Dict[str, Any]:
    """Cevaplardan (veya 'Atla'dan) teknik spesifikasyon üretir.

    Args:
        body: `{prompt, answers, skipped}`.

    Returns:
        Dict[str, Any]: `{spec, source}`.
    """
    return await build_spec(make_client(await get_all_settings()), body.prompt,
                            [a.model_dump() for a in body.answers], body.skipped)


# ---------------------------------------------------------------------------
# Ajan çalıştırmaları
# ---------------------------------------------------------------------------

class AgentRunIn(BaseModel):
    """Ajan çalıştırma gövdesi."""

    prompt: str = Field(..., min_length=3)
    name: Optional[str] = None
    chat_id: Optional[int] = None
    strict_mode: bool = False
    send_email: bool = False
    base_upload_id: Optional[str] = None
    security_action: Optional[Literal["approve", "redact"]] = None


async def _get_run(run_id: int) -> Dict[str, Any]:
    """Çalıştırmayı sözlük olarak getirir.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: `AgentRun` + `plan`.

    Raises:
        HTTPException: Bulunamazsa.
    """
    async with session_scope() as session:
        run = await session.get(AgentRun, run_id)
        if run is None:
            raise HTTPException(404, "Çalıştırma bulunamadı.")
        data = agent_run_to_dict(run)
        data["_plan"] = run.plan
        data["_zip"] = run.zip_path
        return data


@app.post("/api/agent/runs")
async def start_agent_run(body: AgentRunIn) -> Dict[str, Any]:
    """Yeni otonom proje üretimini başlatır.

    Args:
        body: Spesifikasyon ve seçenekler.

    Returns:
        Dict[str, Any]: `AgentRun`.
    """
    settings = await get_all_settings()
    if not settings.get("api_key") and "integrate.api.nvidia.com" in str(settings.get("base_url")):
        raise HTTPException(400, "Önce Ayarlar bölümünden API anahtarını girin.")
    body.prompt = _secret_check(settings, body.prompt, body.security_action)
    upload_store.REDACT_SECRETS = settings.get("secret_guard") != "off"
    if body.base_upload_id:
        if not _valid_upload(body.base_upload_id):
            raise HTTPException(404, "Güncellenecek proje diskte bulunamadı (silinmiş olabilir). ZIP'i yeniden yükleyin.")
        meta = await asyncio.to_thread(upload_store.load_meta, body.base_upload_id)
        if not meta.get("readable_count"):
            raise HTTPException(400, "Yüklenen dosyada okunabilir metin/kod dosyası yok.")
    return await RUN_MANAGER.start(body.prompt, body.name or "", body.chat_id, body.strict_mode, body.send_email,
                                   body.base_upload_id)


@app.get("/api/agent/runs")
async def list_agent_runs() -> List[Dict[str, Any]]:
    """Çalıştırmaları en yeniden eskiye listeler.

    Returns:
        List[Dict[str, Any]]: `AgentRun[]`.
    """
    async with session_scope() as session:
        rows = (await session.execute(select(AgentRun).order_by(AgentRun.id.desc()).limit(100))).scalars().all()
        return [agent_run_to_dict(r) for r in rows]


@app.get("/api/agent/runs/{run_id}")
async def get_agent_run(run_id: int) -> Dict[str, Any]:
    """Çalıştırma ayrıntısı: plan, dosya listesi ve klasör ağacı.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: `{run, plan, files, tree}`.
    """
    data = await _get_run(run_id)
    plan = data.pop("_plan")
    data.pop("_zip")
    listing = RUN_MANAGER.file_listing(run_id, plan)
    return {"run": data, "plan": plan, **listing}


@app.get("/api/agent/runs/{run_id}/file")
async def get_agent_file(run_id: int, path: str = Query(...)) -> Dict[str, Any]:
    """Üretilmiş bir dosyanın içeriğini döndürür.

    Args:
        run_id: Kimlik.
        path: Göreli yol.

    Returns:
        Dict[str, Any]: `{path, content}`.
    """
    rel = safe_relpath(path)
    if rel is None:
        raise HTTPException(400, "Geçersiz yol.")
    target = RUN_MANAGER.project_dir(run_id) / rel
    if not target.is_file():
        raise HTTPException(404, "Dosya henüz yok.")
    try:
        return {"path": rel, "content": target.read_text(encoding="utf-8")}
    except UnicodeDecodeError:
        return {"path": rel, "content": "(ikili dosya)"}


@app.get("/api/agent/runs/{run_id}/events")
async def agent_events(run_id: int, request: Request) -> StreamingResponse:
    """Çalıştırma olaylarını SSE olarak akıtır (önce geçmiş, sonra canlı).

    Args:
        run_id: Kimlik.
        request: İstek (bağlantı kopmasını izlemek için).

    Returns:
        StreamingResponse: `text/event-stream`.
    """
    data = await _get_run(run_id)
    plan = data.pop("_plan")
    data.pop("_zip")

    async def generate() -> AsyncIterator[str]:
        """Olay akışı.

        Yields:
            str: SSE çerçeveleri.
        """
        queue = RUN_MANAGER.subscribe(run_id)
        try:
            yield sse("run", data)
            if plan:
                yield sse("plan", plan)
            last_id = 0
            for event in await RUN_MANAGER.events(run_id):
                last_id = event["id"]
                yield sse("event", event)
            if not RUN_MANAGER.is_active(run_id):
                final = await _get_run(run_id)
                final.pop("_plan", None)
                final.pop("_zip", None)
                yield sse("end", final)
                return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item["event"] == "event" and item["data"].get("id", 0) <= last_id:
                    continue
                yield sse(item["event"], item["data"])
                if item["event"] == "end":
                    return
        finally:
            RUN_MANAGER.unsubscribe(run_id, queue)

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


async def _control(run_id: int, action: str) -> Dict[str, Any]:
    """Duraklat/devam/iptal eylemini uygular.

    Args:
        run_id: Kimlik.
        action: pause | resume | cancel.

    Returns:
        Dict[str, Any]: Güncel `AgentRun`.
    """
    if not RUN_MANAGER.is_active(run_id):
        raise HTTPException(409, "Çalıştırma aktif değil.")
    await getattr(RUN_MANAGER, action)(run_id)
    if action == "pause":
        await RUN_MANAGER.update(run_id, status="paused")
    await asyncio.sleep(0.05)
    data = await _get_run(run_id)
    data.pop("_plan")
    data.pop("_zip")
    return data


@app.post("/api/agent/runs/{run_id}/pause")
async def pause_run(run_id: int) -> Dict[str, Any]:
    """Çalıştırmayı duraklatır.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: `AgentRun`.
    """
    return await _control(run_id, "pause")


@app.post("/api/agent/runs/{run_id}/resume")
async def resume_run(run_id: int) -> Dict[str, Any]:
    """Çalıştırmayı devam ettirir.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: `AgentRun`.
    """
    return await _control(run_id, "resume")


@app.post("/api/agent/runs/{run_id}/cancel")
async def cancel_run(run_id: int) -> Dict[str, Any]:
    """Çalıştırmayı iptal eder.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: `AgentRun`.
    """
    return await _control(run_id, "cancel")


@app.get("/api/agent/runs/{run_id}/diff")
async def agent_run_diff(run_id: int, path: Optional[str] = Query(None)) -> Dict[str, Any]:
    """Güncelleme çalıştırmasında bir dosyanın (veya tümünün) orijinale göre farkını döndürür.

    Args:
        run_id: Kimlik.
        path: Göreli yol (boşsa tüm değişiklikler).

    Returns:
        Dict[str, Any]: `{path, status, diff, added, removed}`.
    """
    from backend.project_editor import diff_stats, run_change_status, run_diff

    await _get_run(run_id)
    run_dir = RUNS_DIR / str(run_id)
    if not (run_dir / "original").exists():
        raise HTTPException(400, "Bu çalıştırma bir güncelleme değil; fark yok.")
    rel = safe_relpath(path) if path else None
    if path and rel is None:
        raise HTTPException(400, "Geçersiz yol.")
    statuses = await asyncio.to_thread(run_change_status, run_dir)
    diff = await asyncio.to_thread(run_diff, run_dir, rel)
    added, removed = diff_stats(diff)
    return {"path": rel, "status": statuses.get(rel, "unchanged") if rel else "all", "diff": diff[:2_000_000],
            "added": added, "removed": removed}


@app.get("/api/agent/runs/{run_id}/download")
async def download_run(run_id: int, format: str = Query(
        "zip", pattern="^(zip|txt|diff|original|cleaned|cleanup)$")) -> FileResponse:
    """Projeyi (o ana kadar üretilen haliyle) ZIP veya birleştirilmiş TXT olarak indirir.

    Args:
        run_id: Kimlik.
        format: zip | txt | diff | original (temizlik öncesi ZIP) | cleaned (temizlenmiş ZIP) | cleanup (rapor).

    Returns:
        FileResponse: Dosya.
    """
    data = await _get_run(run_id)
    if format in ("original", "cleaned", "cleanup"):
        run_dir = RUNS_DIR / str(run_id)
        try:
            status = await asyncio.to_thread(cleanup_service.read_status, run_dir)
        except cleanup_service.CleanupError as exc:
            raise HTTPException(500, str(exc)) from exc
        if not status["has_cleanup"]:
            raise HTTPException(404, "Bu çalıştırmada temizlik yapılmamış.")
        if format == "cleanup":
            report = run_dir / "cleanup" / "temizlik_raporu.txt"
            report.write_text(cleanup_service.cleanup_diff_text(status), encoding="utf-8")
            return FileResponse(report, media_type="text/plain; charset=utf-8", filename=report.name)
        name = status.get("original_zip" if format == "original" else "cleaned_zip")
        if not name or not (run_dir / name).exists():
            raise HTTPException(404, "Arşiv bulunamadı.")
        return FileResponse(run_dir / name, media_type="application/zip", filename=name)
    project_dir = RUN_MANAGER.project_dir(run_id)
    if not project_dir.exists() or not any(project_dir.rglob("*")):
        raise HTTPException(404, "Henüz üretilmiş dosya yok.")
    name = data["name"] or f"run-{run_id}"
    merger = ProjectMerger(project_dir, (data.get("_plan") or {}).get("zip_top") or name)
    run_dir = RUNS_DIR / str(run_id)
    final_zip = data.get("_zip")
    try:
        if format == "diff":
            from backend.project_editor import run_diff
            if not (run_dir / "original").exists():
                raise HTTPException(400, "Bu çalıştırma bir güncelleme değil; fark dosyası yok.")
            diff_path = run_dir / "fark.diff"
            diff_path.write_text(await asyncio.to_thread(run_diff, run_dir), encoding="utf-8")
            return FileResponse(diff_path, media_type="text/x-diff; charset=utf-8", filename=f"{name}.diff")
        if format == "zip":
            if final_zip and Path(final_zip).exists() and not RUN_MANAGER.is_active(run_id):
                path = Path(final_zip)
            else:
                path = await asyncio.to_thread(merger.write_zip, run_dir / f"{name}_partial_{uuid.uuid4().hex[:6]}.zip")
            return FileResponse(path, media_type="application/zip", filename=f"{name}.zip")
        path = await asyncio.to_thread(merger.write_merged_txt, run_dir / f"{name}_merged.txt")
        return FileResponse(path, media_type="text/plain; charset=utf-8", filename=f"{name}_merged.txt")
    except OSError as exc:
        raise HTTPException(500, f"Paket oluşturulamadı: {exc}") from exc


# ---------------------------------------------------------------------------
# Gereksiz / tekrarlayan dosya temizliği (çift çıktı, geri alınabilir)
# ---------------------------------------------------------------------------

def _repackage(run_dir: Path, name: str, zip_path: Optional[str], zip_top: Optional[str] = None) -> None:
    """Temizlik/geri yükleme sonrası ana ZIP ve TXT paketini etkin proje klasöründen yeniden üretir.

    Args:
        run_dir: `runs/<id>` klasörü.
        name: Proje adı.
        zip_path: Kayıtlı ana ZIP yolu.
        zip_top: ZIP içi kök klasör adı (güncelleme modunda yüklenen projenin kökü).
    """
    import zipfile

    merger = ProjectMerger(run_dir / "project", zip_top or name)
    target = Path(zip_path) if zip_path else run_dir / f"{name}.zip"
    merger.write_zip(target)
    merger.write_merged_txt(run_dir / f"{name}_merged.txt")
    extras = [(run_dir / "RAPOR.md", "_degisiklikler/RAPOR.md"), (run_dir / "fark.diff", "_degisiklikler/fark.diff")]
    present = [(src, arc) for src, arc in extras if src.exists()]
    if present:
        with zipfile.ZipFile(target, "a", compression=zipfile.ZIP_DEFLATED) as archive:
            for src, arc in present:
                archive.write(src, arc)


async def _cleanup_target(run_id: int) -> Dict[str, Any]:
    """Temizlik için çalıştırmayı doğrular (aktif çalıştırmalar temizlenemez)."""
    data = await _get_run(run_id)
    if RUN_MANAGER.is_active(run_id):
        raise HTTPException(409, "Çalıştırma sürerken temizlik yapılamaz; bitmesini bekleyin veya iptal edin.")
    return data


@app.get("/api/agent/runs/{run_id}/cleanup")
async def cleanup_status(run_id: int, preview: bool = Query(False)) -> Dict[str, Any]:
    """Temizlik durumunu (veya `preview=true` ile değişiklik yapmadan analizi) döndürür.

    Args:
        run_id: Kimlik.
        preview: True ise kaldırılacak dosyaları listeler, hiçbir şey değiştirmez.

    Returns:
        Dict[str, Any]: Temizlik durumu / analiz.
    """
    await _get_run(run_id)
    run_dir = RUNS_DIR / str(run_id)
    try:
        if preview:
            return await asyncio.to_thread(cleanup_service.clean_run, run_dir, "", True)
        return await asyncio.to_thread(cleanup_service.read_status, run_dir)
    except cleanup_service.CleanupError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/agent/runs/{run_id}/cleanup")
async def cleanup_run(run_id: int) -> Dict[str, Any]:
    """Gereksiz / tekrarlayan dosyaları temizler; orijinal ve temizlenmiş arşivleri yan yana saklar.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: Temizlik durumu.
    """
    data = await _cleanup_target(run_id)
    run_dir = RUNS_DIR / str(run_id)
    name = data["name"] or f"run-{run_id}"
    try:
        status = await asyncio.to_thread(cleanup_service.clean_run, run_dir, name)
        await asyncio.to_thread(_repackage, run_dir, name, data.get("_zip"), (data.get("_plan") or {}).get("zip_top"))
    except cleanup_service.CleanupError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, f"Temizlik sonrası paketleme başarısız: {exc}") from exc
    return status


@app.post("/api/agent/runs/{run_id}/cleanup/restore")
async def cleanup_restore(run_id: int) -> Dict[str, Any]:
    """Temizlik öncesi orijinali tek tıkla geri yükler.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: Temizlik durumu (`restored=true`).
    """
    data = await _cleanup_target(run_id)
    run_dir = RUNS_DIR / str(run_id)
    name = data["name"] or f"run-{run_id}"
    try:
        status = await asyncio.to_thread(cleanup_service.restore_original, run_dir)
        await asyncio.to_thread(_repackage, run_dir, name, data.get("_zip"), (data.get("_plan") or {}).get("zip_top"))
    except cleanup_service.CleanupError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, f"Geri yükleme sonrası paketleme başarısız: {exc}") from exc
    return status


@app.delete("/api/agent/runs/{run_id}")
async def delete_run(run_id: int) -> Dict[str, Any]:
    """Bitmiş bir çalıştırmayı ve dosyalarını siler.

    Args:
        run_id: Kimlik.

    Returns:
        Dict[str, Any]: `{ok}`.
    """
    if RUN_MANAGER.is_active(run_id):
        raise HTTPException(409, "Aktif çalıştırma silinemez; önce iptal edin.")
    async with session_scope() as session:
        run = await session.get(AgentRun, run_id)
        if run is None:
            raise HTTPException(404, "Çalıştırma bulunamadı.")
        await session.delete(run)
    RUN_MANAGER.delete_run_files(run_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Derlenmiş frontend (opsiyonel): `npm run build` sonrası tek porttan servis
# ---------------------------------------------------------------------------

if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        """Tek sayfa uygulamasını servis eder.

        Args:
            full_path: İstenen yol.

        Returns:
            FileResponse: Statik dosya veya index.html.
        """
        if full_path.startswith("api/"):
            raise HTTPException(404, "Bulunamadı.")
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file() and FRONTEND_DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
