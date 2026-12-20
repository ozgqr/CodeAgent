# FILE: backend/database.py
"""Tek kullanıcılı (local-first) SQLite veri katmanı.

Sohbetler, dallanmalı mesaj ağacı (id/parent_id), projeler (kalıcı bilgi tabanı),
yazım stilleri, MCP sunucu kayıtları, ayarlar ve ajan çalıştırmaları burada tutulur.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from dotenv import load_dotenv
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.services.secret_store import delete_secret, get_secret_store, set_secret

logger = logging.getLogger("ai_studio.database")

BACKEND_DIR: Path = Path(__file__).resolve().parent
load_dotenv(BACKEND_DIR / ".env")
load_dotenv(BACKEND_DIR.parent / ".env")

DATA_DIR: Path = Path(os.getenv("AI_STUDIO_DATA_DIR", str(BACKEND_DIR / "data"))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH: Path = Path(os.getenv("AI_STUDIO_DB_PATH", str(DATA_DIR / "ai_studio.db"))).resolve()
DATABASE_URL: str = f"sqlite+aiosqlite:///{DB_PATH.as_posix()}"


def utcnow() -> datetime:
    """Zaman dilimi bilgili UTC şimdiki zamanı döndürür.

    Returns:
        datetime: UTC zaman damgası.
    """
    return datetime.now(timezone.utc)


def iso(dt: Optional[datetime]) -> Optional[str]:
    """Bir datetime değerini ISO-8601 metnine çevirir.

    Args:
        dt: Dönüştürülecek zaman (None olabilir).

    Returns:
        Optional[str]: ISO metni veya None.
    """
    try:
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except (AttributeError, ValueError) as exc:
        logger.debug("iso() conversion error: %s", exc)
        return None


class Base(DeclarativeBase):
    """Tüm ORM modelleri için bildirimsel taban sınıf."""


class Setting(Base):
    """Anahtar/değer ayar kaydı (değer JSON olarak saklanır)."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Style(Base):
    """Yazım stili (Normal, Özlü, Açıklayıcı, Resmi veya kullanıcı tanımlı)."""

    __tablename__ = "styles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Project(Base):
    """Proje klasörü: özel talimatlar ve RAG bilgi tabanı."""

    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    custom_instructions: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ProjectFile(Base):
    """Projeye yüklenmiş ve RAG için indekslenmiş dosya kaydı."""

    __tablename__ = "project_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    mime_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="processing")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Chat(Base):
    """Sohbet kapsayıcısı. `active_leaf_id` seçili dalın uç mesajıdır."""

    __tablename__ = "chats"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(512), default="Yeni Sohbet")
    project_id: Mapped[Optional[int]] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    style_id: Mapped[Optional[int]] = mapped_column(ForeignKey("styles.id", ondelete="SET NULL"), nullable=True)
    active_leaf_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Message(Base):
    """Ağaç yapısındaki mesaj düğümü (dallanma için parent_id)."""

    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), nullable=True, index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text, default="")
    reasoning: Mapped[str] = mapped_column(Text, default="")
    tool_calls: Mapped[Any] = mapped_column(JSON, default=list)
    artifacts: Mapped[Any] = mapped_column(JSON, default=list)
    upload_ids: Mapped[Any] = mapped_column(JSON, default=list, nullable=True)
    model: Mapped[str] = mapped_column(String(256), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class McpServer(Base):
    """Kullanıcının tanımladığı MCP stdio sunucusu."""

    __tablename__ = "mcp_servers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    command: Mapped[str] = mapped_column(String(1024))
    args: Mapped[Any] = mapped_column(JSON, default=list)
    env: Mapped[Any] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentRun(Base):
    """Agentic modda başlatılan bir proje üretim çalıştırması."""

    __tablename__ = "agent_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(256), default="proje")
    prompt: Mapped[str] = mapped_column(Text, default="")
    chat_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="queued")
    strict_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    send_email: Mapped[bool] = mapped_column(Boolean, default=False)
    mode: Mapped[str] = mapped_column(String(16), default="create", nullable=True)
    base_upload_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    plan: Mapped[Any] = mapped_column(JSON, nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    total_files: Mapped[int] = mapped_column(Integer, default=0)
    done_files: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    output_dir: Mapped[str] = mapped_column(String(1024), default="")
    zip_path: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    email_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentEventRow(Base):
    """Ajan çalıştırmasının kalıcı olay günlüğü."""

    __tablename__ = "agent_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text, default="")
    file: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    data: Mapped[Any] = mapped_column(JSON, default=dict)


_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def get_engine() -> AsyncEngine:
    """Global async motoru (ilk çağrıda) oluşturup döndürür.

    Returns:
        AsyncEngine: SQLAlchemy async motoru.
    """
    global _engine
    try:
        if _engine is None:
            _engine = create_async_engine(DATABASE_URL, echo=False, connect_args={"check_same_thread": False})
        return _engine
    except Exception as exc:
        logger.exception("Could not create database engine: %s", exc)
        raise


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Global oturum fabrikasını döndürür.

    Returns:
        async_sessionmaker[AsyncSession]: Oturum fabrikası.
    """
    global _session_factory
    try:
        if _session_factory is None:
            _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False, autoflush=False)
        return _session_factory
    except Exception as exc:
        logger.exception("Could not create session factory: %s", exc)
        raise


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """İşlem (transaction) kapsamlı bir oturum sağlar; hata olursa geri alır.

    Yields:
        AsyncSession: Açık veritabanı oturumu.
    """
    session = get_session_factory()()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


BUILTIN_STYLES: List[Dict[str, str]] = [
    {"name": "Normal", "description": "Dengeli ve doğal ton",
     "prompt": "Dengeli, doğal ve yardımsever bir tonla yanıt ver."},
    {"name": "Özlü", "description": "Kısa ve nokta atışı",
     "prompt": "Yanıtlarını mümkün olduğunca kısa, net ve doğrudan tut. Gereksiz giriş ve tekrar kullanma."},
    {"name": "Açıklayıcı", "description": "Adım adım, öğretici",
     "prompt": "Konuyu adım adım, gerekçeleriyle ve örneklerle açıkla. Kavramları öğretir gibi anlat."},
    {"name": "Resmi", "description": "Profesyonel ve yapılandırılmış",
     "prompt": "Resmi, profesyonel ve yapılandırılmış bir dil kullan; başlıklar ve maddelerle düzenle."},
]


# Eski veritabanlarına eklenmesi gereken sütunlar: (tablo, sütun, SQL tipi)
_COLUMN_MIGRATIONS: List[tuple[str, str, str]] = [
    ("messages", "upload_ids", "JSON"),
    ("agent_runs", "mode", "VARCHAR(16) DEFAULT 'create'"),
    ("agent_runs", "base_upload_id", "VARCHAR(64)"),
]


async def _migrate(conn: Any) -> None:
    """Mevcut SQLite dosyasında eksik sütunları ekler (veri kaybı olmadan, idempotent).

    Args:
        conn: Açık async bağlantı.
    """
    from sqlalchemy import text

    for table, column, sql_type in _COLUMN_MIGRATIONS:
        try:
            rows = (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()
            if column not in {row[1] for row in rows}:
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
                logger.info("Schema updated: added %s.%s", table, column)
        except Exception as exc:
            logger.error("Schema migration failed (%s.%s): %s", table, column, exc)
            raise


async def _backup_db_if_exists() -> None:
    """Mevcut veritabanı dosyasını yedekler (ai_studio.db.bak)."""
    try:
        if DB_PATH.exists():
            backup_path = DB_PATH.with_suffix(".db.bak")
            shutil.copy2(DB_PATH, backup_path)
            logger.info("Database backup created: %s", backup_path)
    except Exception as exc:
        logger.warning("Could not back up database: %s", exc)


async def _migrate_secrets_to_store() -> bool:
    """Veritabanındaki düz metin gizli ayarları güvenli depoya taşır.

    Returns:
        bool: En az bir değer veritabanından temizlendiyse True.
    """
    moved = False
    try:
        store = get_secret_store()
        async with session_scope() as session:
            for key in SECRET_SETTING_KEYS:
                row = await session.get(Setting, key)
                if row is None or not row.value:
                    continue
                value = str(row.value)
                if not store.get_secret(key):
                    set_secret(key, value)
                # Yalnızca depoda doğrulanmış bir değer varsa veritabanından temizle (veri kaybını önle)
                if store.get_secret(key):
                    row.value = None
                    moved = True
                    logger.info("Secret setting moved to secure store: %s (%s)", key, store.get_backend())
                else:
                    logger.warning("Could not verify secret in secure store, kept in database: %s", key)
    except Exception as exc:
        logger.warning("Error while migrating secrets: %s", exc)
    return moved


async def init_db() -> None:
    """Tabloları oluşturur, yedek alır, şemayı geçirir ve yerleşik stilleri ekler."""
    try:
        # Veritabanı dosyası varsa yedek al
        await _backup_db_if_exists()

        async with get_engine().begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await _migrate(conn)

        # Eski düz metin gizli ayarları secret store'a taşı; taşındıysa yedeği de yenile
        # (eski .bak dosyasında anahtarlar düz metin kalmasın).
        if await _migrate_secrets_to_store():
            await _backup_db_if_exists()

        async with session_scope() as session:
            for style in BUILTIN_STYLES:
                existing = (await session.execute(select(Style).where(Style.name == style["name"]))).scalar_one_or_none()
                if existing is None:
                    session.add(Style(name=style["name"], description=style["description"],
                                      prompt=style["prompt"], is_builtin=True))
            # Uygulama yeniden başlatıldığında yarıda kalmış çalıştırmaları işaretle.
            stale = (await session.execute(select(AgentRun).where(
                AgentRun.status.in_(["queued", "planning", "generating", "validating", "packaging", "paused"])))).scalars().all()
            for run in stale:
                run.status = "failed"
                run.error = "Sunucu yeniden başlatıldı; çalıştırma yarıda kaldı."
                run.finished_at = utcnow()
        logger.info("Database ready: %s", DB_PATH)
    except Exception as exc:
        logger.exception("Could not initialize database: %s", exc)
        raise


async def dispose_db() -> None:
    """Motoru kapatır (uygulama kapanışında)."""
    global _engine, _session_factory
    try:
        if _engine is not None:
            await _engine.dispose()
    except Exception as exc:
        logger.warning("Error while disposing engine: %s", exc)
    finally:
        _engine = None
        _session_factory = None


# ---------------------------------------------------------------------------
# Ayarlar
# ---------------------------------------------------------------------------

SETTING_DEFAULTS: Dict[str, Any] = {
    "api_key": os.getenv("NVIDIA_API_KEY", os.getenv("OPENAI_API_KEY", "")),
    "base_url": os.getenv("LLM_BASE_URL", "https://integrate.api.nvidia.com/v1"),
    "model": os.getenv("LLM_MODEL", "nvidia/nemotron-3-ultra-550b-a55b"),
    "temperature": float(os.getenv("LLM_TEMPERATURE", "0.6")),
    "max_tokens": int(os.getenv("LLM_MAX_TOKENS", "4096")),
    "chunk_token_budget": int(os.getenv("CHUNK_TOKEN_BUDGET", "15000")),
    "strict_mode": False,
    "email_on_complete": os.getenv("EMAIL_ON_COMPLETE", "false").lower() == "true",
    "smtp_host": os.getenv("SMTP_HOST", "smtp.gmail.com"),
    "smtp_port": int(os.getenv("SMTP_PORT", "587")),
    "smtp_use_tls": os.getenv("SMTP_USE_TLS", "true").lower() == "true",
    "smtp_user": os.getenv("SMTP_USER", ""),
    "smtp_password": os.getenv("SMTP_PASSWORD", ""),
    "smtp_from": os.getenv("SMTP_FROM", ""),
    "smtp_to": os.getenv("SMTP_TO", ""),
    # Arayüz dili (tr | en)
    "language": os.getenv("UI_LANGUAGE", "tr"),
    # GitHub kişisel erişim belirteci (GitHub MCP sunucusuna ve bağlantı testine verilir)
    "github_token": os.getenv("GITHUB_TOKEN", os.getenv("GITHUB_PERSONAL_ACCESS_TOKEN", "")),
    # ntfy.sh anlık bildirim konusu (boşsa kapalı)
    "ntfy_topic": os.getenv("NTFY_TOPIC", ""),
    "ntfy_server": os.getenv("NTFY_SERVER", "https://ntfy.sh"),
    # Kurulum sihirbazında seçilen çalışma klasörü (filesystem MCP sunucusu için)
    "workspace_dir": os.getenv("CODEAGENT_WORKSPACE_DIR", ""),
    # Kurulum sihirbazı tamamlandı / atlandı mı
    "setup_done": False,
    # Gizli bilgi koruması: off | warn
    "secret_guard": os.getenv("SECRET_GUARD", "warn"),
}

SECRET_SETTING_KEYS = ("api_key", "smtp_password", "github_token")


async def get_all_settings() -> Dict[str, Any]:
    """.env varsayılanlarının üzerine veritabanındaki ayarları bindirerek döndürür.
    Hassas anahtarlar (api_key, smtp_password, github_token) secret store'dan okunur.

    Returns:
        Dict[str, Any]: Etkin ayarlar.
    """
    merged: Dict[str, Any] = dict(SETTING_DEFAULTS)
    try:
        async with session_scope() as session:
            rows = (await session.execute(select(Setting))).scalars().all()
            for row in rows:
                if row.key in merged and row.value is not None:
                    merged[row.key] = row.value

        # Hassas anahtarları secret store'dan oku (veritabanı değerini ezer)
        store = get_secret_store()
        for key in SECRET_SETTING_KEYS:
            secret_val = store.get_secret(key)
            if secret_val is not None:
                merged[key] = secret_val
    except Exception as exc:
        logger.warning("Could not read settings, using defaults: %s", exc)
    return merged


async def update_settings(values: Dict[str, Any]) -> Dict[str, Any]:
    """Verilen ayarları kaydeder ve güncel ayarları döndürür.
    Hassas anahtarlar (api_key, smtp_password, github_token) secret store'a yazılır.

    Args:
        values: Güncellenecek anahtar/değerler (bilinmeyen anahtarlar yok sayılır).

    Returns:
        Dict[str, Any]: Güncel etkin ayarlar.
    """
    try:
        async with session_scope() as session:
            for key, value in values.items():
                if key not in SETTING_DEFAULTS:
                    continue
                if key in SECRET_SETTING_KEYS:
                    # Hassas anahtarlar secret store'a
                    if value is not None and value != "":
                        set_secret(key, str(value))
                    else:
                        delete_secret(key)
                    # Veritabanında None olarak bırak (veya satırı silme)
                    row = await session.get(Setting, key)
                    if row is not None:
                        row.value = None
                else:
                    row = await session.get(Setting, key)
                    if row is None:
                        session.add(Setting(key=key, value=value))
                    else:
                        row.value = value
    except Exception as exc:
        logger.exception("Could not save settings: %s", exc)
        raise
    return await get_all_settings()


# ---------------------------------------------------------------------------
# Serileştiriciler
# ---------------------------------------------------------------------------

def style_to_dict(style: Style) -> Dict[str, Any]:
    """Style modelini API sözlüğüne çevirir.

    Args:
        style: ORM nesnesi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `Style` şeması.
    """
    try:
        return {"id": style.id, "name": style.name, "description": style.description or "",
                "prompt": style.prompt or "", "is_builtin": bool(style.is_builtin)}
    except Exception as exc:
        logger.error("style_to_dict error: %s", exc)
        raise


def project_to_dict(project: Project, file_count: int = 0) -> Dict[str, Any]:
    """Project modelini API sözlüğüne çevirir.

    Args:
        project: ORM nesnesi.
        file_count: Projedeki dosya sayısı.

    Returns:
        Dict[str, Any]: Sözleşmedeki `Project` şeması.
    """
    try:
        return {"id": project.id, "name": project.name, "description": project.description or "",
                "custom_instructions": project.custom_instructions or "", "file_count": file_count,
                "created_at": iso(project.created_at), "updated_at": iso(project.updated_at)}
    except Exception as exc:
        logger.error("project_to_dict error: %s", exc)
        raise


def project_file_to_dict(record: ProjectFile) -> Dict[str, Any]:
    """ProjectFile modelini API sözlüğüne çevirir.

    Args:
        record: ORM nesnesi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `ProjectFile` şeması.
    """
    try:
        return {"id": record.id, "project_id": record.project_id, "filename": record.filename,
                "mime_type": record.mime_type, "size_bytes": record.size_bytes, "status": record.status,
                "chunk_count": record.chunk_count, "token_count": record.token_count, "error": record.error,
                "created_at": iso(record.created_at)}
    except Exception as exc:
        logger.error("project_file_to_dict error: %s", exc)
        raise


def chat_to_dict(chat: Chat) -> Dict[str, Any]:
    """Chat modelini API sözlüğüne çevirir.

    Args:
        chat: ORM nesnesi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `Chat` şeması.
    """
    try:
        return {"id": chat.id, "title": chat.title, "project_id": chat.project_id, "style_id": chat.style_id,
                "active_leaf_id": chat.active_leaf_id, "created_at": iso(chat.created_at),
                "updated_at": iso(chat.updated_at)}
    except Exception as exc:
        logger.error("chat_to_dict error: %s", exc)
        raise


def message_to_dict(msg: Message) -> Dict[str, Any]:
    """Message modelini API sözlüğüne çevirir.

    Args:
        msg: ORM nesnesi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `Message` şeması.
    """
    try:
        return {"id": msg.id, "chat_id": msg.chat_id, "parent_id": msg.parent_id, "role": msg.role,
                "content": msg.content or "", "reasoning": msg.reasoning or "",
                "tool_calls": msg.tool_calls or [], "artifacts": msg.artifacts or [],
                "upload_ids": list(msg.upload_ids or []),
                "model": msg.model or "", "prompt_tokens": msg.prompt_tokens or 0,
                "completion_tokens": msg.completion_tokens or 0, "created_at": iso(msg.created_at)}
    except Exception as exc:
        logger.error("message_to_dict error: %s", exc)
        raise


def mcp_server_to_dict(server: McpServer, runtime: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """McpServer modelini çalışma zamanı durumuyla birlikte sözlüğe çevirir.

    Args:
        server: ORM nesnesi.
        runtime: MCP yöneticisinden gelen `{status, error, tools}` bilgisi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `McpServer` şeması.
    """
    try:
        rt = runtime or {}
        return {"id": server.id, "name": server.name, "command": server.command,
                "args": list(server.args or []), "env": dict(server.env or {}), "enabled": bool(server.enabled),
                "status": rt.get("status", "stopped"), "error": rt.get("error"), "tools": rt.get("tools", [])}
    except Exception as exc:
        logger.error("mcp_server_to_dict error: %s", exc)
        raise


def agent_run_to_dict(run: AgentRun) -> Dict[str, Any]:
    """AgentRun modelini API sözlüğüne çevirir.

    Args:
        run: ORM nesnesi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `AgentRun` şeması.
    """
    try:
        return {"id": run.id, "name": run.name, "prompt": run.prompt, "chat_id": run.chat_id,
                "status": run.status, "strict_mode": bool(run.strict_mode), "send_email": bool(run.send_email),
                "mode": run.mode or "create", "base_upload_id": run.base_upload_id,
                "progress": round(float(run.progress or 0.0), 1), "total_files": run.total_files,
                "done_files": run.done_files, "error": run.error,
                "zip_ready": bool(run.zip_path and Path(run.zip_path).exists()),
                "email_status": run.email_status, "created_at": iso(run.created_at),
                "finished_at": iso(run.finished_at)}
    except Exception as exc:
        logger.error("agent_run_to_dict error: %s", exc)
        raise


def agent_event_to_dict(row: AgentEventRow) -> Dict[str, Any]:
    """AgentEventRow modelini API sözlüğüne çevirir.

    Args:
        row: ORM nesnesi.

    Returns:
        Dict[str, Any]: Sözleşmedeki `AgentEvent` şeması.
    """
    try:
        return {"id": row.id, "run_id": row.run_id, "ts": iso(row.ts), "kind": row.kind,
                "message": row.message, "file": row.file, "data": row.data or {}}
    except Exception as exc:
        logger.error("agent_event_to_dict error: %s", exc)
        raise


def dumps(value: Any) -> str:
    """Türkçe karakterleri koruyarak JSON'a çevirir.

    Args:
        value: Serileştirilecek değer.

    Returns:
        str: JSON metni.
    """
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        logger.error("JSON serialization error: %s", exc)
        return "{}"
