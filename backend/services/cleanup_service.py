# FILE: backend/services/cleanup_service.py
"""Ajan çıktılarında gereksiz / tekrarlayan dosya temizliği (çift çıktılı, geri alınabilir).

Temizlik hiçbir zaman orijinal durumu yok etmez:

    runs/<id>/project/                 → etkin (temizlenmiş) proje
    runs/<id>/cleanup/original/        → temizlik öncesi tam kopya (geri yükleme kaynağı)
    runs/<id>/<ad>_original.zip        → orijinal arşiv
    runs/<id>/<ad>_cleaned.zip         → temizlenmiş arşiv
    runs/<id>/cleanup/cleanup.json     → kaldırılan dosyalar, nedenleri, boyutlar

Aday dosyalar:
  * Ad kalıpları: ``*_old.*``, ``*_copy.*``, ``*_backup.*``, ``* - Kopya.*``, ``* (1).*``, ``*.bak``, ``*.tmp``,
    ``*.orig``, ``*~``, ``*.swp`` …
  * Geçici / üretilmiş dosyalar: ``__pycache__``, ``*.pyc``, ``.DS_Store``, ``Thumbs.db``.
  * İçerik kopyaları: başka bir dosyayla **birebir aynı içerikte** ve adı onun bir varyantı olan dosyalar
    (ör. ``utils.py`` ↔ ``utils2.py`` / ``utils_new.py`` / ``helpers/utils.py``). Boş/çok küçük dosyalar ve
    ``__init__.py`` gibi kasıtlı tekrarlar asla kopya sayılmaz.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "_degisiklikler", "dist", "build"}
JUNK_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
JUNK_SUFFIXES = (".pyc", ".pyo", ".swp", ".swo")

REDUNDANT_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[._-](old|eski)(\.[^.]+)?$", re.IGNORECASE), "eski sürüm (_old)"),
    (re.compile(r"[._-](copy|kopya)(\d*)(\.[^.]+)?$", re.IGNORECASE), "kopya (_copy)"),
    (re.compile(r" - (copy|kopya)( \(\d+\))?(\.[^.]+)?$", re.IGNORECASE), "kopya (- Kopya)"),
    (re.compile(r"[._-]backup(\d*)(\.[^.]+)?$", re.IGNORECASE), "yedek (_backup)"),
    (re.compile(r" \(\d+\)(\.[^.]+)?$"), "numaralı kopya ( (1) )"),
    (re.compile(r"\.(bak|tmp|temp|orig|rej)$", re.IGNORECASE), "yedek / geçici uzantı"),
    (re.compile(r"~$"), "editör yedeği (~)"),
)

# İçerik kopyası sayılmayacak dosyalar (kasıtlı olarak aynı olabilirler)
NEVER_DUPLICATE = {"__init__.py", ".gitkeep", ".keep", "py.typed", "license", "license.txt", "license.md",
                   ".gitignore", ".npmignore", ".env.example"}
MIN_DUPLICATE_BYTES = 64

CLEANUP_DIRNAME = "cleanup"
META_NAME = "cleanup.json"


class CleanupError(Exception):
    """Temizlik yapılamadığında fırlatılır."""


def _now() -> str:
    """ISO biçiminde UTC zaman damgası."""
    return datetime.now(timezone.utc).isoformat()


def _iter_files(root: Path) -> List[Path]:
    """Atlanan klasörler dışındaki tüm dosyaları sıralı döndürür.

    Args:
        root: Proje kökü.

    Returns:
        List[Path]: Dosya yolları.
    """
    out: List[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts[:-1]):
            continue
        out.append(path)
    return out


def _variant_key(name: str) -> str:
    """Dosya adını varyant karşılaştırması için sadeleştirir (utils_v2.py → utils.py).

    Args:
        name: Dosya adı.

    Returns:
        str: Sadeleştirilmiş ad (küçük harf).
    """
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = re.sub(r"( - (copy|kopya))?( \(\d+\))?$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"[._-]?(old|new|eski|yeni|copy|kopya|backup|final|tmp|temp|v?\d+)$", "", stem,
                  flags=re.IGNORECASE)
    return (stem + ("." + ext if ext else "")).lower()


def _redundant_reason(rel: str) -> Optional[str]:
    """Dosyanın gereksiz olma nedenini döndürür (değilse None).

    Args:
        rel: Proje köküne göre yol.

    Returns:
        Optional[str]: Neden.
    """
    parts = rel.split("/")
    name = parts[-1]
    if any(part in JUNK_DIRS for part in parts[:-1]):
        return "önbellek klasörü"
    if name.lower() in JUNK_NAMES or name.lower().endswith(JUNK_SUFFIXES):
        return "geçici / üretilmiş dosya"
    for pattern, reason in REDUNDANT_PATTERNS:
        if pattern.search(name):
            return reason
    return None


def _sha256(path: Path) -> str:
    """Dosya içeriğinin SHA-256 özeti."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def analyze(root: Path) -> Dict[str, Any]:
    """Projeyi değiştirmeden temizlenecek dosyaları belirler.

    Args:
        root: Proje kökü.

    Returns:
        Dict[str, Any]: `{removed: [{path, reason, size, kept?}], duplicate_groups: [[...]], scanned}`.
    """
    files = _iter_files(root)
    removed: Dict[str, Dict[str, Any]] = {}
    for path in files:
        rel = path.relative_to(root).as_posix()
        reason = _redundant_reason(rel)
        if reason:
            removed[rel] = {"path": rel, "reason": reason, "size": path.stat().st_size}

    by_hash: Dict[str, List[Path]] = {}
    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel in removed or path.name.lower() in NEVER_DUPLICATE:
            continue
        try:
            if path.stat().st_size < MIN_DUPLICATE_BYTES:
                continue
            by_hash.setdefault(_sha256(path), []).append(path)
        except OSError:
            continue

    groups: List[List[str]] = []
    suspects: List[Dict[str, Any]] = []
    for paths in by_hash.values():
        if len(paths) < 2:
            continue
        # Varyant adına göre grupla: yalnızca adı birbirinin varyantı olan aynı içerikli dosyalar kopyadır.
        by_variant: Dict[str, List[Path]] = {}
        for path in paths:
            by_variant.setdefault(_variant_key(path.name), []).append(path)
        for same in by_variant.values():
            if len(same) < 2:
                continue
            # Tutulacak dosya: adı sade olan (varyant anahtarına eşit), sonra en sığ, sonra en kısa yol.
            ordered = sorted(same, key=lambda p: (p.name.lower() != _variant_key(p.name),
                                                  len(p.relative_to(root).parts), len(p.as_posix()), p.as_posix()))
            keep_path = ordered[0]
            keep = keep_path.relative_to(root).as_posix()
            group = [keep]
            for dup in ordered[1:]:
                rel = dup.relative_to(root).as_posix()
                group.append(rel)
                if dup.name.lower() == keep_path.name.lower():
                    # Aynı ad, farklı klasör (ör. iki paketteki config.json): kasıtlı olabilir → yalnızca raporla.
                    suspects.append({"path": rel, "reason": f"aynı içerik ve ad ({keep})", "size": dup.stat().st_size,
                                     "kept": keep})
                    continue
                removed[rel] = {"path": rel, "reason": f"içerik kopyası ({keep})", "size": dup.stat().st_size,
                                "kept": keep}
            groups.append(group)

    return {"removed": sorted(removed.values(), key=lambda x: x["path"]), "duplicate_groups": groups,
            "suspects": sorted(suspects, key=lambda x: x["path"]), "scanned": len(files)}


def _zip_dir(source: Path, out_path: Path, top: str) -> int:
    """Klasörü `top/` kökü altında ZIP'ler.

    Args:
        source: Kaynak klasör.
        out_path: Hedef ZIP.
        top: Arşiv içi kök klasör adı.

    Returns:
        int: Arşiv boyutu (bayt).
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".zip.part")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in _iter_files(source):
            archive.write(path, f"{top}/{path.relative_to(source).as_posix()}")
    tmp.replace(out_path)
    return out_path.stat().st_size


def _dir_size(root: Path) -> int:
    """Klasördeki dosyaların toplam boyutu."""
    return sum(p.stat().st_size for p in _iter_files(root))


def _meta_path(run_dir: Path) -> Path:
    return run_dir / CLEANUP_DIRNAME / META_NAME


def read_status(run_dir: Path) -> Dict[str, Any]:
    """Kayıtlı temizlik durumunu döndürür.

    Args:
        run_dir: `runs/<id>` klasörü.

    Returns:
        Dict[str, Any]: Durum (`has_cleanup=False` ise temizlik yapılmamış).
    """
    meta_file = _meta_path(run_dir)
    if not meta_file.exists():
        return {"has_cleanup": False, "restored": False, "removed": [], "duplicate_groups": [], "suspects": [],
                "removed_count": 0, "original_size": 0, "cleaned_size": 0, "space_saved": 0,
                "original_zip": None, "cleaned_zip": None}
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CleanupError(f"Temizlik kaydı okunamadı: {exc}") from exc
    meta["has_cleanup"] = True
    meta["original_zip_exists"] = bool(meta.get("original_zip")) and (run_dir / meta["original_zip"]).exists()
    meta["cleaned_zip_exists"] = bool(meta.get("cleaned_zip")) and (run_dir / meta["cleaned_zip"]).exists()
    return meta


def clean_run(run_dir: Path, name: str, dry_run: bool = False) -> Dict[str, Any]:
    """Çalıştırmanın proje klasörünü temizler; orijinali ve iki arşivi yan yana saklar.

    Tekrar çağrılırsa ilk orijinal korunur (orijinal hiçbir zaman üzerine yazılmaz).

    Args:
        run_dir: `runs/<id>` klasörü.
        name: Proje adı (arşiv adları için).
        dry_run: True ise yalnızca analiz döndürür, hiçbir şey değiştirmez.

    Returns:
        Dict[str, Any]: Temizlik durumu (`read_status` biçimi) veya analiz.

    Raises:
        CleanupError: Proje klasörü yoksa veya kopyalama başarısızsa.
    """
    project = run_dir / "project"
    if not project.is_dir():
        raise CleanupError("Bu çalıştırmada temizlenecek proje dosyası yok.")
    report = analyze(project)
    if dry_run:
        return {**report, "removed_count": len(report["removed"]), "dry_run": True}

    cleanup_dir = run_dir / CLEANUP_DIRNAME
    original = cleanup_dir / "original"
    previous = read_status(run_dir) if _meta_path(run_dir).exists() else None
    try:
        if not original.exists():
            shutil.copytree(project, original)
        for item in report["removed"]:
            target = (project / item["path"]).resolve()
            if project.resolve() in target.parents and target.is_file():
                target.unlink()
        # Boşalan klasörleri sil (yalnızca temizlik sonucu boşalanlar).
        for folder in sorted((p for p in project.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            try:
                if not any(folder.iterdir()):
                    folder.rmdir()
            except OSError:
                pass
        safe = re.sub(r"[^\w.-]+", "_", name).strip("._") or "proje"
        original_zip = f"{safe}_original.zip"
        cleaned_zip = f"{safe}_cleaned.zip"
        _zip_dir(original, run_dir / original_zip, f"{safe}_original")
        _zip_dir(project, run_dir / cleaned_zip, f"{safe}_cleaned")
    except OSError as exc:
        raise CleanupError(f"Temizlik başarısız: {exc}") from exc

    # Daha önce yapılmış temizliklerin kaldırdıklarını da listede tut (birikimli).
    removed = report["removed"]
    if previous and not previous.get("restored"):
        known = {r["path"] for r in removed}
        removed = sorted(removed + [r for r in previous.get("removed", []) if r["path"] not in known],
                         key=lambda x: x["path"])
    original_size = _dir_size(original)
    cleaned_size = _dir_size(project)
    meta = {
        "name": name, "created_at": _now(), "restored": False, "removed": removed,
        "removed_count": len(removed), "duplicate_groups": report["duplicate_groups"],
        "suspects": report["suspects"],
        "scanned": report["scanned"], "original_size": original_size, "cleaned_size": cleaned_size,
        "space_saved": max(0, original_size - cleaned_size), "original_zip": original_zip, "cleaned_zip": cleaned_zip,
    }
    cleanup_dir.mkdir(parents=True, exist_ok=True)
    _meta_path(run_dir).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return read_status(run_dir)


def restore_original(run_dir: Path) -> Dict[str, Any]:
    """Temizlik öncesi orijinali proje klasörüne geri yükler (arşivler korunur).

    Args:
        run_dir: `runs/<id>` klasörü.

    Returns:
        Dict[str, Any]: Güncel temizlik durumu (`restored=True`).

    Raises:
        CleanupError: Orijinal kopya yoksa.
    """
    original = run_dir / CLEANUP_DIRNAME / "original"
    project = run_dir / "project"
    if not original.is_dir():
        raise CleanupError("Geri yüklenecek orijinal bulunamadı (temizlik yapılmamış).")
    staging = run_dir / CLEANUP_DIRNAME / "restore_tmp"
    try:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(original, staging)
        if project.exists():
            shutil.rmtree(project)
        staging.replace(project)
    except OSError as exc:
        raise CleanupError(f"Geri yükleme başarısız: {exc}") from exc
    meta_file = _meta_path(run_dir)
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    meta.update({"restored": True, "restored_at": _now(), "cleaned_size": _dir_size(project)})
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return read_status(run_dir)


def cleanup_diff_text(status: Dict[str, Any]) -> str:
    """Kaldırılan dosyaların okunabilir raporu.

    Args:
        status: `read_status` çıktısı.

    Returns:
        str: Metin rapor.
    """
    lines = [f"# Temizlik raporu — {status.get('name', '')}", "",
             f"Tarih: {status.get('created_at', '-')}",
             f"Kaldırılan dosya: {status.get('removed_count', 0)}",
             f"Orijinal boyut: {status.get('original_size', 0)} bayt · Temizlenmiş: {status.get('cleaned_size', 0)} bayt",
             ""]
    if status.get("restored"):
        lines += [f"Not: Orijinal geri yüklendi ({status.get('restored_at', '')}).", ""]
    for item in status.get("removed", []):
        lines.append(f"- {item['path']}  ({item['reason']}, {item.get('size', 0)} bayt)")
    if status.get("suspects"):
        lines += ["", "## Silinmeyen olası kopyalar (kontrol edin)"]
        lines += [f"- {item['path']}  ({item['reason']})" for item in status["suspects"]]
    return "\n".join(lines) + "\n"
