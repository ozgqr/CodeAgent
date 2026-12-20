# FILE: backend/mcp_client.py
"""MCP (Model Context Protocol) stdio istemcisi.

Kullanıcının JSON yapılandırmasındaki `command` + `args` ile MCP sunucularını alt süreç
olarak başlatır, stdin/stdout üzerinden satır sınırlı JSON-RPC 2.0 ile haberleşir,
`tools/list` ile araçları çeker, OpenAI function-calling şemasına çevirir ve
`tools/call` ile çalıştırır. Alt süreçler (ve çocukları) güvenle sonlandırılır.

Windows uyumluluğu için asyncio alt süreçleri yerine iş parçacıklı `subprocess.Popen`
kullanılır (uvicorn'un olay döngüsü türünden bağımsız çalışır).

PART D: Per-chat/server tool filtering ve dynamic tool injection cap (top-k relevance).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("ai_studio.mcp")

PROTOCOL_VERSION: str = "2024-11-05"
REQUEST_TIMEOUT: float = 60.0
INIT_TIMEOUT: float = 45.0

# Araç seçimi: toplam araç sayısı eşiği aşarsa mesajla en ilgili en fazla MAX_TOOLS_PER_CHAT araç gönderilir
# (çok sayıda araç her istekte binlerce token ekler ve bazı modellerde gecikme/zaman aşımı yapar).
MAX_TOOLS_PER_CHAT: int = 20
MIN_TOOLS_PER_CHAT: int = 12
TOOL_SELECTION_THRESHOLD: int = 40
_WORD_RE = re.compile(r"[0-9a-zçğıöşü]{3,}")


def _words(text: str) -> Set[str]:
    """Metni küçük harfli kelime köklerine (ilk 5 harf) ayırır; Türkçe ekler eşleşmeyi bozmasın diye."""
    lowered = (text or "").replace("I", "ı").replace("İ", "i").lower().replace("_", " ").replace("-", " ")
    return {w[:5] for w in _WORD_RE.findall(lowered)}


def select_tools(tools: List[Dict[str, Any]], query: str, limit: int = MAX_TOOLS_PER_CHAT) -> List[Dict[str, Any]]:
    """Araç listesi büyükse sorguyla en ilgili araçları seçer (top-k).

    Puan: araç adı/açıklaması ile sorgu kelimelerinin örtüşmesi (ad eşleşmesi daha değerli) + sunucu adı sorguda
    geçiyorsa bonus. Sıfır puanlı araçlar, en çok puan alan sunucuların araçlarıyla MIN_TOOLS_PER_CHAT'e tamamlanır.

    Args:
        tools: OpenAI function şemaları.
        query: Kullanıcının son mesajı (ve bağlam).
        limit: En fazla araç sayısı.

    Returns:
        List[Dict[str, Any]]: Seçilen araçlar (özgün sırada).
    """
    if len(tools) <= TOOL_SELECTION_THRESHOLD:
        return tools
    q = _words(query)
    scored: List[Tuple[float, int]] = []
    server_score: Dict[str, float] = {}
    for idx, tool in enumerate(tools):
        fn = tool["function"]
        server, _, short = fn["name"].partition("__")
        name_words = _words(short)
        desc_words = _words(fn.get("description", ""))
        score = 3.0 * len(q & name_words) + 1.0 * len(q & desc_words)
        if _words(server) & q:
            score += 2.0
        scored.append((score, idx))
        server_score[server] = server_score.get(server, 0.0) + score
    chosen = [idx for score, idx in sorted(scored, key=lambda x: (-x[0], x[1])) if score > 0][:limit]
    if len(chosen) < MIN_TOOLS_PER_CHAT:
        ranked_servers = sorted(server_score, key=lambda s: -server_score[s])
        for server in ranked_servers:
            for idx, tool in enumerate(tools):
                if len(chosen) >= MIN_TOOLS_PER_CHAT:
                    break
                if idx not in chosen and tool["function"]["name"].startswith(server + "__"):
                    chosen.append(idx)
    keep = set(chosen)
    return [tool for idx, tool in enumerate(tools) if idx in keep]


class MCPError(Exception):
    """MCP iletişim hatası."""


def parse_mcp_config(text: str) -> List[Dict[str, Any]]:
    """Kullanıcının yapıştırdığı JSON yapılandırmasını sunucu listesine çevirir.

    Desteklenen biçimler:
      - Claude Desktop / CodeAgent: `{"mcpServers": {"ad": {"command": ..., "args": [...], "env": {...}}}}`
      - Ad eşlemesi: `{"ad": {"command": ...}}`
      - Tek sunucu: `{"name": "ad", "command": ..., "args": [...]}`
      - Liste: `[{"name": ..., "command": ...}, ...]`

    Args:
        text: JSON metni.

    Returns:
        List[Dict[str, Any]]: `{name, command, args, env}` sözlükleri.

    Raises:
        ValueError: JSON geçersizse veya komut eksikse.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Geçersiz JSON: {exc.msg} (satır {exc.lineno})") from exc
    entries: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(data, list):
        entries = [(str(item.get("name", f"server{i}")), item) for i, item in enumerate(data) if isinstance(item, dict)]
    elif isinstance(data, dict):
        if isinstance(data.get("mcpServers"), dict):
            entries = [(name, cfg) for name, cfg in data["mcpServers"].items() if isinstance(cfg, dict)]
        elif "command" in data:
            entries = [(str(data.get("name", "mcp-server")), data)]
        else:
            entries = [(name, cfg) for name, cfg in data.items() if isinstance(cfg, dict) and "command" in cfg]
    servers: List[Dict[str, Any]] = []
    for name, cfg in entries:
        command = str(cfg.get("command") or "").strip()
        if not command:
            raise ValueError(f"'{name}' için 'command' alanı zorunlu.")
        args = cfg.get("args") or []
        env = cfg.get("env") or {}
        if not isinstance(args, list) or not isinstance(env, dict):
            raise ValueError(f"'{name}': 'args' dizi, 'env' nesne olmalı.")
        servers.append({"name": name.strip() or "mcp-server", "command": command,
                        "args": [str(a) for a in args], "env": {str(k): str(v) for k, v in env.items()}})
    if not servers:
        raise ValueError("Yapılandırmada MCP sunucusu bulunamadı.")
    return servers


def _safe_name(text: str, limit: int = 24) -> str:
    """OpenAI fonksiyon adı için güvenli parça üretir ([a-zA-Z0-9_-]).

    Args:
        text: Kaynak metin.
        limit: Azami uzunluk.

    Returns:
        str: Temizlenmiş ad.
    """
    try:
        cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", text)[:limit]
        return cleaned or "x"
    except TypeError:
        return "x"


class MCPServerProcess:
    """Tek bir MCP stdio sunucu alt sürecini yönetir."""

    def __init__(self, server_id: int, name: str, command: str, args: List[str], env: Dict[str, str]) -> None:
        """Süreç tanımını saklar.

        Args:
            server_id: Veritabanı kimliği.
            name: Görünen ad.
            command: Çalıştırılacak komut.
            args: Komut argümanları.
            env: Ek ortam değişkenleri.
        """
        self.server_id = server_id
        self.name = name
        self.command = command
        self.args = args
        self.env = env
        self.proc: Optional[subprocess.Popen[bytes]] = None
        self.status: str = "stopped"
        self.error: Optional[str] = None
        self.tools: List[Dict[str, Any]] = []
        self.stderr_tail: Deque[str] = deque(maxlen=40)
        self._pending: Dict[int, Tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]] = {}
        self._next_id = 1
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()

    def _resolve_command(self) -> List[str]:
        """Komutu PATH üzerinde çözer (Windows'ta npx -> npx.cmd gibi).

        Returns:
            List[str]: Çalıştırılabilir komut satırı.

        Raises:
            MCPError: Komut bulunamazsa.
        """
        resolved = shutil.which(self.command)
        if resolved is None and os.path.isfile(self.command):
            resolved = self.command
        if resolved is None:
            raise MCPError(f"Komut bulunamadı: '{self.command}'. PATH'te olduğundan emin olun.")
        return [resolved, *self.args]

    async def start(self) -> None:
        """Alt süreci başlatır, el sıkışmayı yapar ve araç listesini çeker.

        Raises:
            MCPError: Başlatma veya el sıkışma başarısız olursa.
        """
        try:
            await self.stop()
            self.status = "starting"
            self.error = None
            cmd = self._resolve_command()
            env = {**os.environ, **self.env}
            kwargs: Dict[str, Any] = {}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                kwargs["start_new_session"] = True
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         env=env, bufsize=0, **kwargs)
            threading.Thread(target=self._read_stdout, daemon=True, name=f"mcp-out-{self.name}").start()
            threading.Thread(target=self._read_stderr, daemon=True, name=f"mcp-err-{self.name}").start()
            await self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "clientInfo": {"name": "ai-studio", "version": "1.0.0"},
            }, timeout=INIT_TIMEOUT)
            await self.notify("notifications/initialized", {})
            await self.refresh_tools()
            self.status = "running"
            logger.info("MCP server started: %s (%d tools)", self.name, len(self.tools))
        except Exception as exc:
            tail = " | ".join(list(self.stderr_tail)[-5:])
            self.error = f"{exc}" + (f" — stderr: {tail}" if tail else "")
            self.status = "error"
            await self.stop(keep_status=True)
            raise MCPError(self.error) from exc

    def _read_stdout(self) -> None:
        """stdout'tan JSON-RPC yanıtlarını okuyup bekleyen Future'ları çözer (iş parçacığı)."""
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    self.stderr_tail.append(f"[stdout] {line[:200]}")
                    continue
                if not isinstance(msg, dict) or "id" not in msg or ("result" not in msg and "error" not in msg):
                    continue  # bildirim veya sunucu isteği: yok say
                with self._lock:
                    entry = self._pending.pop(int(msg["id"]), None) if isinstance(msg["id"], int) else None
                if entry is None:
                    continue
                loop, fut = entry
                loop.call_soon_threadsafe(self._resolve_future, fut, msg)
        except Exception as exc:
            logger.debug("MCP stdout reader stopped (%s): %s", self.name, exc)
        finally:
            self._fail_pending("MCP sunucusu bağlantıyı kapattı.")
            if self.status == "running":
                self.status = "error"
                self.error = "Sunucu beklenmedik şekilde kapandı."

    @staticmethod
    def _resolve_future(fut: asyncio.Future[Any], msg: Dict[str, Any]) -> None:
        """Future'ı yanıta göre tamamlar (olay döngüsü iş parçacığında).

        Args:
            fut: Bekleyen Future.
            msg: JSON-RPC yanıtı.
        """
        try:
            if fut.done():
                return
            if "error" in msg:
                err = msg["error"] or {}
                fut.set_exception(MCPError(f"{err.get('message', 'MCP hatası')} (kod {err.get('code')})"))
            else:
                fut.set_result(msg.get("result"))
        except asyncio.InvalidStateError:
            pass

    def _fail_pending(self, reason: str) -> None:
        """Bekleyen tüm istekleri hatayla sonlandırır.

        Args:
            reason: Hata açıklaması.
        """
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for loop, fut in pending:
            try:
                loop.call_soon_threadsafe(lambda f=fut: f.done() or f.set_exception(MCPError(reason)))
            except RuntimeError:
                pass

    def _read_stderr(self) -> None:
        """stderr satırlarını tanılama için saklar (iş parçacığı)."""
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    self.stderr_tail.append(text[:300])
        except Exception as exc:
            logger.debug("MCP stderr reader stopped: %s", exc)

    def _write(self, payload: Dict[str, Any]) -> None:
        """JSON-RPC mesajını stdin'e yazar.

        Args:
            payload: Gönderilecek mesaj.

        Raises:
            MCPError: Süreç çalışmıyorsa.
        """
        proc = self.proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise MCPError("MCP süreci çalışmıyor.")
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                proc.stdin.write(data)
                proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise MCPError(f"MCP sürecine yazılamadı: {exc}") from exc

    async def request(self, method: str, params: Dict[str, Any], timeout: float = REQUEST_TIMEOUT) -> Any:
        """JSON-RPC isteği gönderip yanıtı bekler.

        Args:
            method: Yöntem adı.
            params: Parametreler.
            timeout: Saniye cinsinden zaman aşımı.

        Returns:
            Any: `result` alanı.

        Raises:
            MCPError: Hata veya zaman aşımında.
        """
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            self._pending[req_id] = (loop, fut)
        try:
            await asyncio.to_thread(self._write, {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise MCPError(f"'{method}' isteği {timeout:.0f} sn içinde yanıtlanmadı.") from exc
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

    async def notify(self, method: str, params: Dict[str, Any]) -> None:
        """Yanıt beklemeyen JSON-RPC bildirimi gönderir.

        Args:
            method: Yöntem adı.
            params: Parametreler.
        """
        try:
            await asyncio.to_thread(self._write, {"jsonrpc": "2.0", "method": method, "params": params})
        except MCPError as exc:
            logger.warning("Could not send MCP notification: %s", exc)

    async def refresh_tools(self) -> List[Dict[str, Any]]:
        """`tools/list` ile (sayfalı) araç listesini çeker.

        Returns:
            List[Dict[str, Any]]: `{name, description, input_schema}` listesi.
        """
        tools: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        try:
            for _ in range(20):
                params: Dict[str, Any] = {"cursor": cursor} if cursor else {}
                result = await self.request("tools/list", params) or {}
                for tool in result.get("tools", []):
                    tools.append({"name": tool.get("name", ""), "description": tool.get("description", ""),
                                  "input_schema": tool.get("inputSchema") or {"type": "object", "properties": {}}})
                cursor = result.get("nextCursor")
                if not cursor:
                    break
        except MCPError as exc:
            logger.warning("%s could not list tools: %s", self.name, exc)
            raise
        self.tools = tools
        return tools

    async def call_tool(self, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Bir aracı çalıştırır ve metin sonucunu döndürür.

        Args:
            tool: Araç adı.
            arguments: Argümanlar.

        Returns:
            Dict[str, Any]: `{"result": str, "is_error": bool}`.
        """
        try:
            result = await self.request("tools/call", {"name": tool, "arguments": arguments}, timeout=120.0) or {}
            parts: List[str] = []
            for item in result.get("content", []):
                kind = item.get("type")
                if kind == "text":
                    parts.append(str(item.get("text", "")))
                elif kind == "resource":
                    res = item.get("resource") or {}
                    parts.append(str(res.get("text") or res.get("uri") or ""))
                elif kind == "image":
                    parts.append(f"[görsel: {item.get('mimeType', 'image')}]")
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            if not parts and "structuredContent" in result:
                parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
            return {"result": "\n".join(parts) or "(boş sonuç)", "is_error": bool(result.get("isError"))}
        except MCPError as exc:
            return {"result": str(exc), "is_error": True}

    async def stop(self, keep_status: bool = False) -> None:
        """Alt süreci ve çocuklarını sonlandırır.

        Args:
            keep_status: True ise hata durumu korunur.
        """
        proc = self.proc
        self.proc = None
        if not keep_status:
            self.status = "stopped"
        self._fail_pending("MCP sunucusu durduruldu.")
        if proc is None:
            return
        try:
            await asyncio.to_thread(self._terminate, proc)
        except Exception as exc:
            logger.warning("Could not terminate MCP process (%s): %s", self.name, exc)

    @staticmethod
    def _terminate(proc: subprocess.Popen[bytes]) -> None:
        """Süreç ağacını önce nazikçe, gerekirse zorla sonlandırır.

        Args:
            proc: Sonlandırılacak süreç.
        """
        try:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is not None:
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                if os.name != "nt":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        proc.kill()
                else:
                    proc.kill()
                proc.wait(timeout=3)
        except Exception as exc:
            logger.debug("Termination error: %s", exc)

    def runtime(self) -> Dict[str, Any]:
        """API için çalışma zamanı durumunu döndürür.

        Returns:
            Dict[str, Any]: `{status, error, tools}`.
        """
        try:
            alive = self.proc is not None and self.proc.poll() is None
            status = self.status if (alive or self.status in ("error", "stopped")) else "error"
            return {"status": status, "error": self.error, "tools": list(self.tools)}
        except Exception as exc:
            return {"status": "error", "error": str(exc), "tools": []}


GITHUB_TOKEN_ENV_KEYS = ("GITHUB_PERSONAL_ACCESS_TOKEN", "GITHUB_TOKEN")


def is_github_server(name: str, command: str = "", args: Optional[List[str]] = None) -> bool:
    """Sunucunun GitHub MCP sunucusu olup olmadığını ad/komut/argümanlardan tahmin eder.

    Args:
        name: Sunucu adı.
        command: Komut.
        args: Argümanlar.

    Returns:
        bool: GitHub sunucusu ise True.
    """
    text = " ".join([name or "", command or "", *[str(a) for a in (args or [])]]).lower()
    return "github" in text


class MCPManager:
    """Tüm MCP sunucularını ve araç adı eşlemelerini yönetir."""

    def __init__(self) -> None:
        """Boş yönetici oluşturur."""
        self.servers: Dict[int, MCPServerProcess] = {}
        self._tool_map: Dict[str, Tuple[int, str]] = {}
        # Ayarlardan gelen GitHub belirteci; GitHub MCP sunucusu başlatılırken ortama eklenir.
        self.github_token: str = ""

    def _effective_env(self, name: str, command: str, args: List[str], env: Dict[str, str]) -> Dict[str, str]:
        """GitHub sunucusu için kayıtlı belirteci ortam değişkenlerine ekler.

        Yapılandırmada belirteç zaten verilmişse (boş değilse) ona dokunulmaz.

        Args:
            name: Sunucu adı.
            command: Komut.
            args: Argümanlar.
            env: Kayıtlı ortam değişkenleri.

        Returns:
            Dict[str, str]: Başlatmada kullanılacak ortam.
        """
        merged = {k: str(v) for k, v in (env or {}).items()}
        if self.github_token and is_github_server(name, command, args):
            for key in GITHUB_TOKEN_ENV_KEYS:
                if not str(merged.get(key) or "").strip() or str(merged.get(key)).startswith("<"):
                    merged[key] = self.github_token
        return merged

    def github_server_ids(self) -> List[int]:
        """Kayıtlı GitHub MCP sunucularının kimliklerini döndürür.

        Returns:
            List[int]: Kimlikler.
        """
        return [sid for sid, srv in self.servers.items() if is_github_server(srv.name, srv.command, srv.args)]

    async def start(self, server_id: int, name: str, command: str, args: List[str], env: Dict[str, str]) -> Dict[str, Any]:
        """Sunucuyu (yeniden) başlatır.

        Args:
            server_id: Veritabanı kimliği.
            name: Ad.
            command: Komut.
            args: Argümanlar.
            env: Ortam değişkenleri.

        Returns:
            Dict[str, Any]: Çalışma zamanı durumu (hata varsa status=error).
        """
        old = self.servers.get(server_id)
        if old is not None:
            await old.stop()
        server = MCPServerProcess(server_id, name, command, args, self._effective_env(name, command, args, env))
        self.servers[server_id] = server
        try:
            await server.start()
        except MCPError as exc:
            logger.error("Could not start MCP '%s': %s", name, exc)
        return server.runtime()

    async def stop(self, server_id: int) -> None:
        """Sunucuyu durdurur ve kayıttan çıkarır.

        Args:
            server_id: Veritabanı kimliği.
        """
        server = self.servers.pop(server_id, None)
        if server is not None:
            await server.stop()

    async def stop_all(self) -> None:
        """Tüm sunucuları durdurur (uygulama kapanışında)."""
        for server_id in list(self.servers):
            try:
                await self.stop(server_id)
            except Exception as exc:
                logger.warning("Could not stop MCP %s: %s", server_id, exc)

    def runtime(self, server_id: int) -> Dict[str, Any]:
        """Sunucunun durumunu döndürür.

        Args:
            server_id: Veritabanı kimliği.

        Returns:
            Dict[str, Any]: `{status, error, tools}`.
        """
        server = self.servers.get(server_id)
        return server.runtime() if server else {"status": "stopped", "error": None, "tools": []}

    def openai_tools(self) -> List[Dict[str, Any]]:
        """Çalışan sunuculardaki araçları OpenAI function şemalarına çevirir.

        Returns:
            List[Dict[str, Any]]: `tools` parametresine verilecek liste.
        """
        tools: List[Dict[str, Any]] = []
        self._tool_map = {}
        try:
            for server_id, server in self.servers.items():
                if server.runtime()["status"] != "running":
                    continue
                for tool in server.tools:
                    fn_name = f"{_safe_name(server.name, 20)}__{_safe_name(tool['name'], 40)}"[:64]
                    self._tool_map[fn_name] = (server_id, tool["name"])
                    schema = tool.get("input_schema") or {"type": "object", "properties": {}}
                    if schema.get("type") != "object":
                        schema = {"type": "object", "properties": {}}
                    tools.append({"type": "function", "function": {
                        "name": fn_name,
                        "description": (f"[{server.name}] " + (tool.get("description") or ""))[:1024],
                        "parameters": schema}})
        except Exception as exc:
            logger.error("Could not build tool schemas: %s", exc)
        return tools

    def server_for(self, fn_name: str) -> str:
        """Fonksiyon adına karşılık gelen sunucu adını döndürür.

        Args:
            fn_name: OpenAI fonksiyon adı.

        Returns:
            str: Sunucu adı ("" bilinmiyorsa).
        """
        entry = self._tool_map.get(fn_name)
        if not entry:
            return ""
        server = self.servers.get(entry[0])
        return server.name if server else ""

    async def execute(self, fn_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Modelin çağırdığı aracı ilgili sunucuda çalıştırır.

        Args:
            fn_name: OpenAI fonksiyon adı.
            arguments: Argümanlar.

        Returns:
            Dict[str, Any]: `{"result": str, "is_error": bool}`.
        """
        entry = self._tool_map.get(fn_name)
        if entry is None:
            return {"result": f"Bilinmeyen araç: {fn_name}", "is_error": True}
        server = self.servers.get(entry[0])
        if server is None:
            return {"result": "Araç sunucusu çalışmıyor.", "is_error": True}
        return await server.call_tool(entry[1], arguments)


MCP_MANAGER = MCPManager()
