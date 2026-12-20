# FILE: backend/services/auth.py
"""LAN modu için erişim belirteci (token) koruması.

Etkinleşme: `LAN_MODE=true` **ve** `APP_ACCESS_TOKEN` dolu. (`openwithphoneaccess.bat` ikisini de ayarlar.)

Kurallar:
  * Yalnızca `/api/...` yolları korunur; arayüzün statik dosyaları (giriş ekranı dahil) serbesttir.
  * `/api/health` ve `/api/auth/check` her zaman serbesttir (arayüz giriş gerekip gerekmediğini öğrenir).
  * Belirteç `Authorization: Bearer <token>` başlığıyla veya (EventSource / indirme bağlantıları için)
    `?token=<token>` parametresiyle gönderilir. Karşılaştırma sabit zamanlıdır.
  * Bu bilgisayardan doğrudan gelen istekler (gerçek soket adresi 127.0.0.1/::1 ve proxy başlığı yok) serbesttir.
  * Vite geliştirme sunucusu (5173) istekleri 127.0.0.1 üzerinden iletir ve `X-Forwarded-For` başlığına gerçek
    istemci adresini **sona ekler** (vite.config.ts → `xfwd: true`). Bu yüzden soket loopback ise başlığın SON
    girdisi gerçek istemci kabul edilir; ilk girdiler istemci tarafından uydurulabileceği için dikkate alınmaz.
    Soket loopback değilse başlık tamamen yok sayılır (doğrudan 8000'e gelen biri başlıkla kendini yerel gösteremez).
"""
from __future__ import annotations

import hmac
import ipaddress
import os
from typing import Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

PUBLIC_API_PATHS = ("/api/health", "/api/auth/check")


def _env_bool(name: str) -> bool:
    """Ortam değişkenini mantıksal değere çevirir."""
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


LAN_TOKEN_KEY = "lan_access_token"
_stored_token: Optional[str] = None
_stored_loaded = False


def env_token() -> Optional[str]:
    """Ortam değişkeninden gelen belirteç (openwithphoneaccess.bat'ta elle yazılmışsa)."""
    token = os.getenv("APP_ACCESS_TOKEN", "").strip()
    if not token or token.upper().startswith("BURAYA"):
        return None
    return token


def stored_token() -> Optional[str]:
    """Ayarlar → Telefon erişimi'nden kaydedilen belirteç (gizli depoda)."""
    global _stored_token, _stored_loaded
    if not _stored_loaded:
        try:
            from backend.services.secret_store import get_secret

            _stored_token = get_secret(LAN_TOKEN_KEY) or None
        except Exception:
            _stored_token = None
        _stored_loaded = True
    return _stored_token


def set_stored_token(token: str) -> str:
    """Belirteci gizli depoya kaydeder.

    Args:
        token: Yeni belirteç (en az 8 karakter).

    Returns:
        str: Kaydedilen belirteç.

    Raises:
        ValueError: Belirteç çok kısaysa / geçersiz karakter içeriyorsa.
    """
    global _stored_token, _stored_loaded
    token = (token or "").strip()
    if len(token) < 8 or len(token) > 128 or any(c.isspace() for c in token) or '"' in token:
        raise ValueError("Belirteç 8-128 karakter olmalı; boşluk ve tırnak içeremez.")
    from backend.services.secret_store import set_secret

    set_secret(LAN_TOKEN_KEY, token)
    _stored_token, _stored_loaded = token, True
    return token


def generate_token() -> str:
    """Yeni rastgele belirteç üretip kaydeder."""
    import secrets as _secrets

    return set_stored_token(_secrets.token_urlsafe(12))


def ensure_token() -> str:
    """Geçerli belirteci döndürür; hiç yoksa üretip kaydeder (openwithphoneaccess.bat kullanır)."""
    return env_token() or stored_token() or generate_token()


def access_token() -> Optional[str]:
    """Etkin erişim belirteci: önce ortam değişkeni, sonra Ayarlar'da kayıtlı olan."""
    return env_token() or stored_token()


def token_source() -> str:
    """Belirtecin kaynağı: env | settings | none."""
    if env_token():
        return "env"
    return "settings" if stored_token() else "none"


def lan_mode() -> bool:
    """Uygulama LAN modunda mı başlatıldı?"""
    return _env_bool("LAN_MODE")


def lan_addresses() -> list:
    """Bu bilgisayarın yerel ağ IPv4 adresleri (varsayılan ağ önce)."""
    import socket

    found: list = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("10.255.255.255", 1))  # paket gönderilmez; yalnızca yönlendirme seçilir
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    out = []
    for ip in found:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_private and not addr.is_loopback and not addr.is_link_local:
            out.append(ip)
    return out


def is_auth_configured() -> bool:
    """LAN modu belirteç koruması etkin mi?"""
    return _env_bool("LAN_MODE") and access_token() is not None


def _is_loopback(host: str) -> bool:
    """Adres loopback (127.0.0.0/8, ::1, ::ffff:127.x) mi?"""
    host = (host or "").strip().strip("[]")
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback


def effective_client(request: Request) -> str:
    """Güvenilir istemci adresi (yukarıdaki kurallara göre).

    Args:
        request: İstek.

    Returns:
        str: İstemci adresi.
    """
    peer = request.client.host if request.client else ""
    if _is_loopback(peer):
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded.strip():
            return forwarded.split(",")[-1].strip()
    return peer


def provided_token(request: Request) -> Optional[str]:
    """İstekteki belirteci başlıktan veya `token` parametresinden okur."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    query = request.query_params.get("token")
    return query.strip() if query else None


def token_valid(token: Optional[str]) -> bool:
    """Belirteci sabit zamanlı karşılaştırır."""
    expected = access_token()
    if not expected or not token:
        return False
    return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


def is_local_request(request: Request) -> bool:
    """İstek bu bilgisayardan mı (proxy üzerinden gelen başka cihazlar hariç)?"""
    return _is_loopback(effective_client(request))


def request_authorized(request: Request) -> bool:
    """İsteğin korumalı API'ye erişip erişemeyeceği."""
    if not is_auth_configured():
        return True
    if _is_loopback(effective_client(request)):
        return True
    return token_valid(provided_token(request))


def _hostname(value: str) -> str:
    """`host:port`, `[::1]:8000` veya URL'den ana makine adını çıkarır."""
    value = (value or "").strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1].split("/", 1)[0]
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value[1:]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _is_local_or_ip(hostname: str) -> bool:
    """localhost ya da bir IP adresi mi? (Alan adları DNS-rebinding saldırısına açıktır.)"""
    if not hostname or hostname == "localhost":
        return bool(hostname)
    extra = {h.strip().lower() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()}
    if hostname in extra:
        return True
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


def host_origin_problem(request: Request) -> Optional[str]:
    """DNS-rebinding ve siteler arası istek (CSRF) denetimi.

    * `Host` başlığı localhost veya bir IP adresi olmalı (kötü niyetli bir alan adı 127.0.0.1'e yönlendirilerek
      uygulamaya erişemesin).
    * Veri değiştiren isteklerde (`POST/PUT/PATCH/DELETE`) `Origin` varsa localhost veya bir IP adresi olmalı
      (ziyaret edilen başka bir web sitesi arka planda istek gönderemesin).

    Args:
        request: İstek.

    Returns:
        Optional[str]: Sorun açıklaması veya None.
    """
    if not _is_local_or_ip(_hostname(request.headers.get("host", ""))):
        return "Geçersiz Host başlığı."
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin and origin != "null" and not _is_local_or_ip(_hostname(origin)):
            return "Başka bir siteden gelen istek reddedildi."
        if origin == "null":
            return "Başka bir siteden gelen istek reddedildi."
    return None


class AuthMiddleware(BaseHTTPMiddleware):
    """Host/Origin denetimi (her zaman) + LAN modunda `/api` isteklerini belirteçle korur."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        problem = host_origin_problem(request)
        if problem:
            return JSONResponse({"detail": problem}, status_code=403)
        path = request.url.path
        if (request.method == "OPTIONS" or not path.startswith("/api/") or path in PUBLIC_API_PATHS
                or request_authorized(request)):
            return await call_next(request)
        return JSONResponse({"detail": "Erişim belirteci gerekli veya hatalı (LAN modu)."}, status_code=401,
                            headers={"WWW-Authenticate": 'Bearer realm="CodeAgent"'})


if __name__ == "__main__":  # openwithphoneaccess.bat: python -m backend.services.auth
    print(ensure_token())
