# FILE: backend/notifier.py
"""Otomatik e-posta bildirim servisi (SMTP / Gmail Uygulama Şifresi).

Ajan çalıştırması tamamlandığında veya kritik hatayla durduğunda rapor gönderir.
20 MB kuralı: ZIP 20 MB altındaysa ek olarak iliştirilir; üstündeyse yalnızca uyarı ve
yerel indirme yolu gövdeye yazılır (harici bulut yüklemesi yapılmaz).
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("ai_studio.notifier")

ATTACHMENT_LIMIT_BYTES: int = 20 * 1024 * 1024
OVERSIZE_NOTICE: str = ("Proje boyutu 20 MB e-posta sınırını aştığı için eklenemedi; "
                        "dosya yerel sunucuda (backend) indirilmeye hazır")


class NotifierError(Exception):
    """E-posta gönderilemediğinde fırlatılır."""


def get_public_base_url() -> str:
    """`PUBLIC_BASE_URL` ortam değişkeninden genel temel URL'yi döndürür.

    Fallback: `http://localhost:8000`. Trailing slash olmadan döner.
    """
    base = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
    return base


@dataclass
class SmtpConfig:
    """SMTP bağlantı ayarları."""

    host: str
    port: int
    user: str
    password: str
    sender: str
    recipient: str
    use_tls: bool = True

    @classmethod
    def from_settings(cls, settings: Dict[str, Any]) -> "SmtpConfig":
        """Ayar sözlüğünden yapılandırma üretir.

        Args:
            settings: `get_all_settings()` çıktısı.

        Returns:
            SmtpConfig: Yapılandırma.
        """
        try:
            user = str(settings.get("smtp_user") or "")
            return cls(host=str(settings.get("smtp_host") or "smtp.gmail.com"),
                       port=int(settings.get("smtp_port") or 587), user=user,
                       password=str(settings.get("smtp_password") or "").replace(" ", ""),
                       sender=str(settings.get("smtp_from") or user),
                       recipient=str(settings.get("smtp_to") or user),
                       use_tls=bool(settings.get("smtp_use_tls", True)))
        except (TypeError, ValueError) as exc:
            raise NotifierError(f"Geçersiz SMTP ayarı: {exc}") from exc

    def validate(self) -> None:
        """Zorunlu alanları denetler.

        Raises:
            NotifierError: Eksik alan varsa.
        """
        missing = [name for name, value in (("SMTP sunucusu", self.host), ("Gönderen e-posta", self.sender),
                                            ("Uygulama şifresi", self.password), ("Alıcı e-posta", self.recipient))
                   if not value]
        if missing:
            raise NotifierError("Eksik e-posta ayarı: " + ", ".join(missing))


@dataclass
class ProjectReport:
    """E-posta raporunun içeriği."""

    project_name: str
    status: str
    file_count: int
    validation_summary: List[str] = field(default_factory=list)
    error: Optional[str] = None
    zip_path: Optional[Path] = None
    download_url: str = ""
    duration_seconds: float = 0.0


def _send_sync(config: SmtpConfig, message: EmailMessage) -> None:
    """E-postayı eşzamanlı gönderir (iş parçacığında çalıştırılır).

    Port 465 için doğrudan SSL, diğerlerinde STARTTLS kullanılır.

    Args:
        config: SMTP ayarları.
        message: Gönderilecek ileti.

    Raises:
        NotifierError: Bağlantı/kimlik doğrulama/gönderim hatasında.
    """
    context = ssl.create_default_context()
    try:
        if config.port == 465:
            with smtplib.SMTP_SSL(config.host, config.port, context=context, timeout=60) as smtp:
                if config.user:
                    smtp.login(config.user, config.password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(config.host, config.port, timeout=60) as smtp:
                smtp.ehlo()
                if config.use_tls:
                    smtp.starttls(context=context)
                    smtp.ehlo()
                if config.user:
                    smtp.login(config.user, config.password)
                smtp.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise NotifierError("Kimlik doğrulama başarısız. Gmail için normal şifre yerine 16 haneli "
                            "Uygulama Şifresi kullanın (README'ye bakın).") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise NotifierError(f"E-posta gönderilemedi: {exc}") from exc


class Notifier:
    """SMTP üzerinden rapor ve test e-postaları gönderir."""

    def __init__(self, config: SmtpConfig) -> None:
        """Bildirim servisini oluşturur.

        Args:
            config: SMTP ayarları.
        """
        self.config = config

    def _base_message(self, subject: str) -> EmailMessage:
        """Başlıkları doldurulmuş boş ileti üretir.

        Args:
            subject: Konu.

        Returns:
            EmailMessage: İleti.
        """
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.config.sender
        msg["To"] = self.config.recipient
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="ai-studio.local")
        return msg

    async def send_test(self) -> str:
        """Ayarları doğrulamak için test e-postası gönderir.

        Returns:
            str: Başarı mesajı.

        Raises:
            NotifierError: Gönderim başarısız olursa.
        """
        self.config.validate()
        msg = self._base_message("AI Studio — Test e-postası")
        msg.set_content("Bu bir test e-postasıdır. SMTP ayarlarınız doğru çalışıyor. ✅")
        await asyncio.to_thread(_send_sync, self.config, msg)
        return f"Test e-postası {self.config.recipient} adresine gönderildi."

    def build_report(self, report: ProjectReport) -> EmailMessage:
        """Proje raporu iletisini (gerekirse ZIP ekiyle) oluşturur.

        Args:
            report: Rapor içeriği.

        Returns:
            EmailMessage: Hazır ileti.
        """
        ok = report.status == "completed"
        subject = f"AI Studio — {'✅ Proje hazır' if ok else '⚠️ Proje durdu'}: {report.project_name}"
        msg = self._base_message(subject)
        lines: List[str] = [
            f"Proje: {report.project_name}",
            f"Durum: {'Tamamlandı' if ok else 'Kritik hata ile durdu'}",
            f"Üretilen dosya sayısı: {report.file_count}",
            f"Süre: {report.duration_seconds / 60:.1f} dakika",
        ]
        if report.error:
            lines.append(f"Hata: {report.error}")
        if report.validation_summary:
            lines.append("")
            lines.append("Doğrulama özeti:")
            lines.extend(f"  • {item}" for item in report.validation_summary)
        attach = False
        download_url = report.download_url
        if report.zip_path and report.zip_path.exists():
            size = report.zip_path.stat().st_size
            if size < ATTACHMENT_LIMIT_BYTES:
                attach = True
                lines.append("")
                lines.append(f"Proje arşivi ekte: {report.zip_path.name} ({size / 1048576:.2f} MB)")
            else:
                lines.append("")
                lines.append(f"{OVERSIZE_NOTICE}.")
                lines.append(f"Yerel yol: {report.zip_path.resolve()}")
                if download_url:
                    lines.append(f"İndirme adresi: {download_url}")
        text = "\n".join(lines)
        msg.set_content(text)
        msg.add_alternative(
            "<html><body style='font-family:Segoe UI,Arial,sans-serif'>"
            f"<h2>{html.escape(subject)}</h2><pre style='font-size:14px;white-space:pre-wrap'>{html.escape(text)}</pre>"
            "</body></html>", subtype="html")
        if attach and report.zip_path:
            msg.add_attachment(report.zip_path.read_bytes(), maintype="application", subtype="zip",
                               filename=report.zip_path.name)
        return msg

    async def send_report(self, report: ProjectReport) -> str:
        """Proje raporunu gönderir.

        Args:
            report: Rapor içeriği.

        Returns:
            str: Başarı mesajı.

        Raises:
            NotifierError: Gönderim başarısız olursa.
        """
        self.config.validate()
        try:
            msg = self.build_report(report)
        except OSError as exc:
            raise NotifierError(f"Rapor hazırlanamadı: {exc}") from exc
        await asyncio.to_thread(_send_sync, self.config, msg)
        return f"Rapor {self.config.recipient} adresine gönderildi."


# ---------------------------------------------------------------------------
# ntfy.sh anlık bildirimleri (opsiyonel)
# ---------------------------------------------------------------------------

async def send_ntfy(server: str, topic: str, title: str, message: str, priority: str = "default",
                    tags: str = "robot") -> str:
    """ntfy sunucusuna anlık bildirim gönderir (telefon uygulamasında görünür).

    Args:
        server: ntfy sunucusu (varsayılan https://ntfy.sh).
        topic: Konu adı (gizli tutulmalı; bilen herkes abone olabilir).
        title: Başlık.
        message: Metin.
        priority: min | low | default | high | urgent.
        tags: Emoji etiketleri (virgülle).

    Returns:
        str: Sonuç mesajı.

    Raises:
        NotifierError: Konu geçersizse veya istek başarısızsa.
    """
    import re as _re

    import httpx

    topic = (topic or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9_-]{1,64}", topic):
        raise NotifierError("ntfy konusu yalnızca harf, rakam, '-' ve '_' içerebilir (en fazla 64 karakter).")
    base = (server or "https://ntfy.sh").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise NotifierError("ntfy sunucu adresi http:// veya https:// ile başlamalı.")
    headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore") or "CodeAgent",
               "Priority": priority, "Tags": tags}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(f"{base}/{topic}", content=message.encode("utf-8"), headers=headers)
    except httpx.HTTPError as exc:
        raise NotifierError(f"ntfy bildirimi gönderilemedi: {exc}") from exc
    if resp.status_code >= 400:
        raise NotifierError(f"ntfy HTTP {resp.status_code}: {resp.text[:200]}")
    return f"Bildirim gönderildi: {base}/{topic}"
