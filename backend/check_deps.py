# FILE: backend/check_deps.py
"""Bağımlılık denetimi ve otomatik kurulum.

Her başlatmada (baslat.bat / openwithphoneaccess.bat / kurulum.bat) çalışır:
  1. backend/requirements.txt içindeki her paketin kurulu ve İÇE AKTARILABİLİR
     olduğunu doğrular (yalnızca "pip'te görünüyor" yetmez; bozuk kurulum da yakalanır).
  2. Eksik/bozuk olanları pip ile kurar; toplu kurulum başarısız olursa paketleri
     tek tek dener, böylece biri (ör. chromadb) kurulamazsa diğerleri yine kurulur.
  3. Frontend için package.json / package-lock.json değiştiyse ya da node_modules
     eksikse npm install çalıştırır (damga dosyası: frontend/node_modules/.deps-stamp).
  4. Node.js / npx yoksa uyarır (frontend ve MCP sunucuları için gerekir).

Çıkış kodu: 0 = zorunlu her şey hazır, 1 = zorunlu paket eksik kaldı.
Kullanım:  backend\\.venv\\Scripts\\python.exe -m backend.check_deps [--no-npm] [--quiet]
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata as md
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQ = ROOT / "backend" / "requirements.txt"
FRONTEND = ROOT / "frontend"
STAMP = FRONTEND / "node_modules" / ".deps-stamp"

# pip dağıtım adı → içe aktarma adı (adlar farklı olanlar)
IMPORT_NAMES = {
    "pymupdf": "fitz",
    "python-docx": "docx",
    "python-multipart": "multipart",
    "python-dotenv": "dotenv",
    "pillow": "PIL",
    "pyyaml": "yaml",
    "uvicorn[standard]": "uvicorn",
}
# Bunlar olmadan uygulama yine çalışır (ilgili özellik kapanır) → yalnızca uyarı
OPTIONAL = {"chromadb", "pytesseract", "keyring", "cryptography"}

QUIET = "--quiet" in sys.argv


def say(msg: str) -> None:
    print(msg, flush=True)


def parse_requirements() -> list[tuple[str, str]]:
    """[(pip_spec, base_name)] döndürür."""
    out = []
    for line in REQ.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name = re.split(r"[<>=!~;\s]", line, 1)[0].strip()
        out.append((line, name.lower()))
    return out


def import_name(base: str) -> str:
    if base in IMPORT_NAMES:
        return IMPORT_NAMES[base]
    plain = base.split("[", 1)[0]
    return IMPORT_NAMES.get(plain, plain.replace("-", "_"))


def is_ok(base: str) -> bool:
    plain = base.split("[", 1)[0]
    try:
        md.version(plain)
    except md.PackageNotFoundError:
        return False
    mod = import_name(base)
    try:
        importlib.invalidate_caches()
        importlib.import_module(mod)
        return True
    except Exception:
        return False


def pip_install(specs: list[str]) -> bool:
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    if QUIET:
        cmd.append("-q")
    cmd += specs
    say("  > pip install " + " ".join(specs))
    return subprocess.call(cmd) == 0


def check_python() -> int:
    if sys.version_info < (3, 10):
        say(f"[ERROR] Python {sys.version.split()[0]} is too old; 3.11 or newer is required.")
        return 1
    reqs = parse_requirements()
    missing = [(spec, base) for spec, base in reqs if not is_ok(base)]
    if not missing:
        say(f"[OK] Python packages are complete ({len(reqs)} packages).")
        return 0
    say("Missing / broken Python packages: " + ", ".join(b for _, b in missing))
    if not pip_install([s for s, _ in missing]):
        say("Bulk install failed; trying packages one by one...")
        for spec, base in missing:
            if not is_ok(base):
                pip_install([spec])
    still = [base for _, base in missing if not is_ok(base.lower())]
    required = [b for b in still if b.split("[", 1)[0] not in OPTIONAL]
    optional = [b for b in still if b.split("[", 1)[0] in OPTIONAL]
    if optional:
        say("[WARNING] Optional packages could not be installed (related feature stays disabled): " + ", ".join(optional))
    if required:
        say("[ERROR] Required packages could not be installed: " + ", ".join(required))
        say("  Check your internet connection and try again:")
        say("  backend\\.venv\\Scripts\\python.exe -m pip install -r backend\\requirements.txt")
        return 1
    say("[OK] Missing Python packages installed.")
    return 0


def _frontend_hash() -> str:
    h = hashlib.sha256()
    for name in ("package.json", "package-lock.json"):
        p = FRONTEND / name
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()


def check_node(run_npm: bool) -> int:
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    node = shutil.which("node")
    if not node or not npm:
        say("[ERROR] Node.js not found. Install the LTS version from https://nodejs.org (required for the frontend).")
        return 1
    if not (shutil.which("npx") or shutil.which("npx.cmd")):
        say("[WARNING] npx not found; MCP servers that run with npx (GitHub etc.) will not start.")
    if not run_npm:
        return 0
    want = _frontend_hash()
    have = STAMP.read_text(encoding="utf-8").strip() if STAMP.exists() else ""
    if (FRONTEND / "node_modules").is_dir() and have == want:
        say("[OK] Frontend packages are up to date.")
        return 0
    say("Installing / updating frontend packages (npm install)...")
    rc = subprocess.call([npm, "install", "--no-audit", "--no-fund"], cwd=str(FRONTEND), shell=os.name == "nt")
    if rc != 0:
        say("[ERROR] npm install failed. Run 'npm install' manually in the frontend folder.")
        return 1
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    STAMP.write_text(_frontend_hash(), encoding="utf-8")  # npm lock dosyasını güncellemiş olabilir
    say("[OK] Frontend packages installed.")
    return 0


def main() -> int:
    say("Checking dependencies...")
    rc = check_python()
    rc |= check_node(run_npm="--no-npm" not in sys.argv)
    return rc


if __name__ == "__main__":
    sys.exit(main())
