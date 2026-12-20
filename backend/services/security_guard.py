# FILE: backend/services/security_guard.py
"""Gizli bilgi sızıntı koruması (Privacy & Secret Leak Guard).

Modele gönderilecek metinlerde API anahtarı, erişim belirteci, özel anahtar, parolalı bağlantı dizesi
gibi gizli bilgileri yakalar. Yanlış alarmları azaltmak için yalnızca belirgin biçimli kalıplar
"engelleyici" (blocking) sayılır; e-posta adresi ve Windows kullanıcı yolu gibi kişisel veriler yalnızca
bilgi amaçlı raporlanır.

Kullanım:
    result = scan_text(text)
    if result["blocking"]: ...           # kullanıcıdan Onayla / Maskele / İptal kararı iste
    clean = sanitize_text(text)          # tüm gizli bilgileri ****son4 biçiminde maskeler
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Tuple, Union

# (ad, açıklama, desen, engelleyici_mi)
_PATTERNS: List[Tuple[str, str, Pattern[str], bool]] = [
    ("nvidia_api_key", "NVIDIA API anahtarı", re.compile(r"\bnvapi-[A-Za-z0-9_-]{20,}"), True),
    ("github_token", "GitHub erişim belirteci",
     re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"), True),
    ("openai_key", "OpenAI / benzeri API anahtarı", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{32,}"), True),
    ("google_api_key", "Google API anahtarı", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), True),
    ("aws_access_key", "AWS erişim anahtarı", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), True),
    ("slack_token", "Slack belirteci", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), True),
    ("private_key", "Özel anahtar (PEM)",
     re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"), True),
    ("jwt", "JWT belirteci", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), True),
    ("connection_string", "Parolalı bağlantı dizesi",
     re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s:/@]+:[^\s@/]{3,}@[^\s]+"), True),
    ("password_assignment", "Parola / gizli anahtar ataması",
     re.compile(r"(?i)\b(?:password|passwd|parola|sifre|şifre|secret|api[_-]?key|access[_-]?token|smtp_password)"
                r"\s*[:=]\s*[\"']?(?!\*{3})([^\s\"'<>{}]{8,})"), True),
    ("email", "E-posta adresi", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), False),
    ("windows_user_path", "Windows kullanıcı yolu", re.compile(r"(?i)\b[A-Z]:\\Users\\[^\\\s\"']+"), False),
]


_PEM_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----",
                        re.DOTALL)


def mask_secret(secret: str, visible: int = 4) -> str:
    """Gizli değeri `****son4` biçiminde maskeler.

    Args:
        secret: Gizli değer.
        visible: Sonda görünür bırakılacak karakter sayısı.

    Returns:
        str: Maskelenmiş değer.
    """
    secret = str(secret or "")
    if not secret:
        return ""
    if len(secret) <= visible + 4:
        return "****"
    return "****" + secret[-visible:]


def _masked_match(name: str, text: str) -> str:
    """Eşleşmenin kullanıcıya gösterilecek maskeli hali."""
    if name == "private_key":
        return "-----BEGIN … PRIVATE KEY----- ****"
    if name == "windows_user_path":
        head, _, user = text.rpartition("\\")
        return f"{head}\\{user[:1]}***"
    if name == "email":
        local, _, domain = text.partition("@")
        return f"{local[:1]}***@{domain}"
    return mask_secret(text)


def scan_text(text: str, include_info: bool = True) -> Dict[str, Any]:
    """Metni gizli bilgilere karşı tarar.

    Args:
        text: Taranacak metin.
        include_info: Engelleyici olmayan (bilgi amaçlı) bulguları da döndür.

    Returns:
        Dict[str, Any]: `{blocking: bool, findings: [{type, label, masked, blocking, line}]}`.
    """
    findings: List[Dict[str, Any]] = []
    seen: set = set()
    text = text or ""
    for name, label, pattern, blocking in _PATTERNS:
        if not blocking and not include_info:
            continue
        for match in pattern.finditer(text):
            value = match.group(0)
            key = (name, value)
            if key in seen:
                continue
            seen.add(key)
            findings.append({"type": name, "label": label, "masked": _masked_match(name, value),
                             "blocking": blocking, "line": text.count("\n", 0, match.start()) + 1})
            if len(findings) >= 50:
                break
    return {"blocking": any(f["blocking"] for f in findings), "findings": findings}


def sanitize_text(text: str, include_info: bool = False) -> str:
    """Metindeki engelleyici gizli bilgileri maskeler.

    Args:
        text: Metin.
        include_info: True ise e-posta ve kullanıcı yollarını da maskeler.

    Returns:
        str: Maskelenmiş metin.
    """
    out = _PEM_BLOCK.sub("-----BEGIN PRIVATE KEY----- [gizli anahtar maskelendi] -----END PRIVATE KEY-----", text or "")
    for name, _label, pattern, blocking in _PATTERNS:
        if not blocking and not include_info:
            continue
        if name == "password_assignment":
            out = pattern.sub(lambda m: m.group(0).replace(m.group(1), mask_secret(m.group(1))), out)
        else:
            out = pattern.sub(lambda m, n=name: _masked_match(n, m.group(0)), out)
    return out


def is_inside(path: Union[str, Path], root: Union[str, Path]) -> bool:
    """Yolun izin verilen kök klasörün içinde olup olmadığını denetler (yol geçişine karşı).

    Args:
        path: Denetlenecek yol.
        root: İzin verilen kök.

    Returns:
        bool: İçerideyse True.
    """
    try:
        resolved = Path(path).resolve()
        base = Path(root).resolve()
        return resolved == base or base in resolved.parents
    except (OSError, RuntimeError):
        return False


def is_sensitive_filename(name: str) -> Optional[str]:
    """Doğrudan gönderilmemesi gereken dosya adlarını tanır (.env, *.db, özel anahtarlar).

    Args:
        name: Dosya adı veya yolu.

    Returns:
        Optional[str]: Neden (hassas değilse None).
    """
    base = Path(str(name)).name.lower()
    if base == ".env" or (base.startswith(".env.") and not base.endswith((".example", ".sample", ".template"))):
        return "ortam değişkeni dosyası (.env)"
    if base.endswith((".db", ".sqlite", ".sqlite3")):
        return "veritabanı dosyası"
    if base in {"id_rsa", "id_ed25519", "id_ecdsa"} or base.endswith((".pem", ".key", ".pfx", ".p12")):
        return "özel anahtar / sertifika"
    return None
