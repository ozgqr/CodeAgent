# FILE: backend/services/upload_store.py
"""Disk tabanlı yükleme deposu (Index-First / Lazy-Loading bağlam mimarisi).

Her yükleme `workspace/uploads/<upload_id>/` altında tutulur:

    meta.json        → ad, tür, oluşturulma zamanı, dosya indeksi (yol, boyut, satır, tür)
    files/...        → çıkarılmış proje ağacı (ZIP; arşivin kendisi çıkarmadan sonra silinir) veya tek dosya
    .parsed/....txt  → PDF/DOCX/XLSX/IPYNB/görsel gibi biçimlerin metin önbelleği

LLM istemine ham içerik değil, yalnızca kompakt bir manifest (ağaç + özet + talimat) girer;
dosyalar `read_file` (satır parçaları) ve `search` ile istek üzerine okunur.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from backend.database import BACKEND_DIR
from backend.services.file_parser import (MAX_UPLOAD_BYTES, ParseError, classify, copy_tree_size, looks_binary,
                                          parse_path, remove_tree, safe_extract_zip, should_skip,
                                          stream_upload_to_disk, _env_int)

logger = logging.getLogger("ai_studio.uploads")

WORKSPACE_DIR: Path = Path(os.getenv("AI_STUDIO_WORKSPACE", str(BACKEND_DIR.parent / "workspace"))).resolve()
UPLOADS_ROOT: Path = (WORKSPACE_DIR / "uploads").resolve()
MAX_ATTACH_CHARS: int = _env_int("MAX_ATTACH_CHARS", 48000)
READ_CHUNK_LINES: int = _env_int("READ_CHUNK_LINES", 200)
MAX_READ_LINES: int = 400
MAX_READ_CHARS: int = _env_int("MAX_READ_CHARS", 12000)
MAX_TREE_ENTRIES: int = 300
LINE_COUNT_LIMIT: int = 20 * 1024 * 1024
_ID_RE = re.compile(r"^[a-f0-9]{12,32}$")

ENTRY_POINT_NAMES: Tuple[str, ...] = (
    "main.py", "app.py", "manage.py", "server.py", "run.py", "__main__.py", "wsgi.py", "asgi.py",
    "index.js", "index.ts", "main.ts", "main.tsx", "main.js", "server.js", "App.tsx", "App.jsx", "App.vue",
    "index.html", "main.go", "main.rs", "Program.cs", "Main.java",
)
MANIFEST_FILES: Tuple[str, ...] = (
    "requirements.txt", "pyproject.toml", "setup.py", "Pipfile", "package.json", "tsconfig.json",
    "vite.config.ts", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "Dockerfile", "docker-compose.yml",
    "README.md", "readme.md", ".env.example", "baslat.bat", "Makefile",
)


class UploadError(Exception):
    """Yükleme bulunamadığında veya geçersiz bir yol istendiğinde fırlatılır."""


@dataclass
class ReadResult:
    """Satır parçalı okuma sonucu."""

    path: str
    start_line: int
    end_line: int
    total_lines: int
    content: str
    truncated: bool
    next_start: Optional[int]


def _now_iso() -> str:
    """UTC zaman damgası döndürür.

    Returns:
        str: ISO-8601.
    """
    return datetime.now(timezone.utc).isoformat()


def validate_id(upload_id: str) -> str:
    """Yükleme kimliğini doğrular (yol geçişine karşı yalnızca onaltılık karakterler).

    Args:
        upload_id: Kimlik.

    Returns:
        str: Doğrulanmış kimlik.

    Raises:
        UploadError: Biçim geçersizse.
    """
    if not isinstance(upload_id, str) or not _ID_RE.match(upload_id):
        raise UploadError("Geçersiz yükleme kimliği.")
    return upload_id


def upload_dir(upload_id: str) -> Path:
    """Yükleme klasörünü döndürür; yolun `workspace/uploads/` içinde kaldığını doğrular.

    Args:
        upload_id: Kimlik.

    Returns:
        Path: Klasör.

    Raises:
        UploadError: Kimlik geçersizse veya kök dışına çıkıyorsa.
    """
    path = (UPLOADS_ROOT / validate_id(upload_id)).resolve()
    if path.parent != UPLOADS_ROOT:
        raise UploadError("Yükleme yolu izin verilen klasörün dışında.")
    return path


def _safe_child(base: Path, rel: str) -> Path:
    """`base` içinde kalan güvenli alt yolu döndürür.

    Args:
        base: Kök klasör.
        rel: Göreli yol.

    Returns:
        Path: Mutlak yol.

    Raises:
        UploadError: Yol geçişi tespit edilirse.
    """
    cleaned = rel.replace("\\", "/").strip().lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise UploadError("Geçersiz dosya yolu.")
    target = (base / "/".join(parts)).resolve()
    root = base.resolve()
    if root not in target.parents:
        raise UploadError("Dosya yolu yükleme klasörünün dışında.")
    return target


def _count_lines(path: Path) -> int:
    """Dosyadaki satır sayısını akış halinde sayar.

    Args:
        path: Dosya.

    Returns:
        int: Satır sayısı.
    """
    try:
        count = 0
        last = b""
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                count += chunk.count(b"\n")
                last = chunk[-1:]
        return count + (1 if last and last != b"\n" else 0)
    except OSError:
        return 0


def _write_meta(folder: Path, meta: Dict[str, Any]) -> None:
    """meta.json dosyasını atomik olarak yazar.

    Args:
        folder: Yükleme klasörü.
        meta: İçerik.
    """
    try:
        tmp = folder / "meta.json.tmp"
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(folder / "meta.json")
    except OSError as exc:
        logger.error("Could not write meta.json: %s", exc)
        raise


def load_meta(upload_id: str) -> Dict[str, Any]:
    """Yüklemenin meta verisini okur.

    Args:
        upload_id: Kimlik.

    Returns:
        Dict[str, Any]: Meta veri.

    Raises:
        UploadError: Yükleme yoksa.
    """
    folder = upload_dir(upload_id)
    try:
        return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise UploadError("Yükleme bulunamadı (silinmiş olabilir).") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise UploadError(f"Yükleme meta verisi okunamadı: {exc}") from exc


def _index_file(folder: Path, rel: str) -> Dict[str, Any]:
    """Tek bir dosyayı indeksler; karmaşık biçimler için metin önbelleği oluşturur.

    Args:
        folder: Yükleme klasörü.
        rel: `files/` altındaki göreli yol.

    Returns:
        Dict[str, Any]: `{path, size, kind, format, lines, readable, warning}`.
    """
    path = folder / "files" / rel
    size = path.stat().st_size
    category = classify(rel)
    entry: Dict[str, Any] = {"path": rel, "size": size, "kind": category, "lines": 0, "readable": False}
    try:
        suffix = PurePosixPath(rel).suffix.lower()
        if category == "text" and suffix not in (".csv", ".tsv", ".ipynb"):
            with path.open("rb") as fh:
                sample = fh.read(8192)
            if looks_binary(sample):
                entry["kind"] = "binary"
                return entry
            entry["readable"] = True
            entry["lines"] = _count_lines(path) if size <= LINE_COUNT_LIMIT else 0
            return entry
        if category == "unknown":
            with path.open("rb") as fh:
                sample = fh.read(8192)
            if looks_binary(sample):
                entry["kind"] = "binary"
                return entry
            entry.update(kind="text", readable=True, lines=_count_lines(path) if size <= LINE_COUNT_LIMIT else 0)
            return entry
        if category == "archive":
            entry["kind"] = "archive"
            return entry
        # Belge, görsel, csv/tsv, ipynb: metne çevirip önbelleğe al.
        doc = parse_path(path, rel)
        if doc.text.strip():
            cache = folder / ".parsed" / (rel + ".txt")
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(doc.text, encoding="utf-8")
            entry["readable"] = True
            entry["lines"] = doc.text.count("\n") + 1
            entry["format"] = doc.format
        if doc.warnings:
            entry["warning"] = "; ".join(doc.warnings)[:300]
        return entry
    except ParseError as exc:
        entry["warning"] = str(exc)[:300]
        return entry
    except OSError as exc:
        entry["warning"] = f"Okunamadı: {exc}"[:300]
        return entry


def _detect(files: List[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """Giriş noktalarını ve proje manifest dosyalarını tespit eder.

    Args:
        files: Dosya indeksi.

    Returns:
        Tuple[List[str], List[str]]: (giriş noktaları, manifest dosyaları), sığdan derine.
    """
    by_depth = sorted(files, key=lambda f: (f["path"].count("/"), f["path"]))
    entries = [f["path"] for f in by_depth if PurePosixPath(f["path"]).name in ENTRY_POINT_NAMES][:8]
    manifests = [f["path"] for f in by_depth if PurePosixPath(f["path"]).name in MANIFEST_FILES][:12]
    return entries, manifests


async def create_upload(upload: Any, original_name: str) -> Dict[str, Any]:
    """Yüklenen dosyayı diske akıtır, ZIP ise güvenle çıkarır ve indeksler.

    Args:
        upload: `fastapi.UploadFile`.
        original_name: Orijinal dosya adı.

    Returns:
        Dict[str, Any]: Yükleme özeti (`summarize_upload` biçiminde).

    Raises:
        ParseError: Boyut sınırı aşılırsa veya arşiv bozuksa.
    """
    import asyncio

    name = PurePosixPath(original_name.replace("\\", "/")).name or "dosya"
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)[:200]
    upload_id = uuid.uuid4().hex[:16]
    folder = upload_dir(upload_id)
    folder.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    try:
        original = folder / "original" / name
        size = await stream_upload_to_disk(upload, original, MAX_UPLOAD_BYTES)
        meta = await asyncio.to_thread(_build_index, folder, upload_id, name, original, size)
        meta["processing_seconds"] = round(time.monotonic() - started, 2)
        _write_meta(folder, meta)
        return summarize_upload(meta, folder)
    except BaseException:
        remove_tree(folder)
        raise


def _build_index(folder: Path, upload_id: str, name: str, original: Path, size: int) -> Dict[str, Any]:
    """Arşivi çıkarır (veya tek dosyayı yerleştirir) ve dosya indeksini oluşturur.

    Args:
        folder: Yükleme klasörü.
        upload_id: Kimlik.
        name: Orijinal ad.
        original: Orijinal dosyanın yolu.
        size: Orijinal boyut.

    Returns:
        Dict[str, Any]: meta.json içeriği.
    """
    files_dir = folder / "files"
    warnings: List[str] = []
    is_archive = classify(name) == "archive"
    if is_archive:
        report = safe_extract_zip(original, files_dir)
        warnings.extend(report.warnings)
        rels = report.extracted
        # Arşiv içeriği çıkarıldı; aynı veriyi diskte iki kez tutmamak için ZIP'in kendisi silinir.
        original.unlink(missing_ok=True)
    else:
        files_dir.mkdir(parents=True, exist_ok=True)
        original.replace(files_dir / name)
        rels = [name]
    try:
        original.parent.rmdir()
    except OSError:
        pass
    files = [_index_file(folder, rel) for rel in sorted(rels) if not should_skip(rel)]
    for f in files:
        if f.get("warning") and len(warnings) < 30:
            warnings.append(f"{f['path']}: {f['warning']}")
    entries, manifests = _detect(files)
    return {
        "upload_id": upload_id, "name": name, "type": "archive" if is_archive else "file",
        "created_at": _now_iso(), "original_size": size, "file_count": len(files),
        "readable_count": sum(1 for f in files if f["readable"]),
        "total_lines": sum(int(f.get("lines") or 0) for f in files),
        "entry_points": entries, "manifests": manifests, "warnings": warnings, "files": files,
    }


def summarize_upload(meta: Dict[str, Any], folder: Optional[Path] = None) -> Dict[str, Any]:
    """API için yükleme özetini üretir (dosya listesi hariç).

    Args:
        meta: meta.json içeriği.
        folder: Disk boyutu hesaplanacak klasör.

    Returns:
        Dict[str, Any]: `UploadInfo` şeması.
    """
    disk = copy_tree_size(folder) if folder is not None else int(meta.get("disk_size", 0))
    return {
        "upload_id": meta["upload_id"], "name": meta["name"], "type": meta.get("type", "file"),
        "created_at": meta.get("created_at"), "file_count": meta.get("file_count", 0),
        "readable_count": meta.get("readable_count", 0), "total_lines": meta.get("total_lines", 0),
        "original_size": meta.get("original_size", 0), "disk_size": disk,
        "entry_points": meta.get("entry_points", []), "manifests": meta.get("manifests", []),
        "warnings": meta.get("warnings", [])[:10],
    }


def list_uploads() -> Dict[str, Any]:
    """`workspace/uploads/` altındaki tüm yüklemeleri listeler.

    Meta verisi bozuk/eksik klasörler de (yarım kalmış yüklemeler) silinebilsinler diye listelenir.

    Returns:
        Dict[str, Any]: `{items, count, total_size, total_files, root}`.
    """
    items: List[Dict[str, Any]] = []
    try:
        if UPLOADS_ROOT.exists():
            for child in UPLOADS_ROOT.iterdir():
                if not child.is_dir() or not _ID_RE.match(child.name):
                    continue
                try:
                    items.append(summarize_upload(load_meta(child.name), child))
                except UploadError:
                    stat_time = datetime.fromtimestamp(child.stat().st_mtime, timezone.utc).isoformat()
                    items.append({"upload_id": child.name, "name": f"(tamamlanmamış) {child.name}", "type": "unknown",
                                  "created_at": stat_time, "file_count": 0, "readable_count": 0, "total_lines": 0,
                                  "original_size": 0, "disk_size": copy_tree_size(child), "entry_points": [],
                                  "manifests": [], "warnings": ["meta.json yok veya bozuk"]})
    except OSError as exc:
        logger.error("Could not list uploads: %s", exc)
    items.sort(key=lambda i: i.get("created_at") or "", reverse=True)
    return {"items": items, "count": len(items), "total_size": sum(i["disk_size"] for i in items),
            "total_files": sum(i["file_count"] for i in items), "root": str(UPLOADS_ROOT)}


def delete_upload(upload_id: str) -> int:
    """Bir yükleme klasörünü siler; silme yalnızca `workspace/uploads/` içinde yapılır.

    Args:
        upload_id: Kimlik.

    Returns:
        int: Boşaltılan bayt.

    Raises:
        UploadError: Kimlik geçersizse veya klasör yoksa.
    """
    folder = upload_dir(upload_id)
    if not folder.is_dir():
        raise UploadError("Yükleme bulunamadı.")
    if folder.is_symlink():
        raise UploadError("Sembolik bağlantı silinmez.")
    freed = copy_tree_size(folder)
    remove_tree(folder)
    return freed


def delete_all_uploads() -> Tuple[int, int]:
    """Tüm yükleme klasörlerini siler.

    Returns:
        Tuple[int, int]: (silinen klasör sayısı, boşaltılan bayt).
    """
    deleted = freed = 0
    try:
        if not UPLOADS_ROOT.exists():
            return 0, 0
        for child in list(UPLOADS_ROOT.iterdir()):
            if child.is_dir() and not child.is_symlink() and _ID_RE.match(child.name):
                try:
                    freed += delete_upload(child.name)
                    deleted += 1
                except UploadError as exc:
                    logger.warning("Could not delete %s: %s", child.name, exc)
    except OSError as exc:
        logger.error("Bulk delete error: %s", exc)
    return deleted, freed


def resolve_path(upload_id: str, rel: str) -> str:
    """İstenen yolu indeksteki gerçek yola çözer.

    Modeller çoğu zaman arşivin ortak kök klasörünü atlar (`src/app.py` ↔ `proje/src/app.py`)
    veya yalnızca dosya adını verir. Birebir eşleşme yoksa sonu eşleşen tek dosya seçilir.

    Args:
        upload_id: Kimlik.
        rel: İstenen göreli yol.

    Returns:
        str: İndeksteki yol (eşleşme yoksa girdi aynen döner).

    Raises:
        UploadError: Birden fazla aday varsa (adaylar mesajda listelenir).
    """
    wanted = re.sub(r"^(\./|/)+", "", rel.replace("\\", "/").strip())
    try:
        paths = [f["path"] for f in load_meta(upload_id).get("files", [])]
    except UploadError:
        return wanted
    if wanted in paths:
        return wanted
    candidates = [p for p in paths if p.endswith("/" + wanted) or p.lower().endswith("/" + wanted.lower())]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise UploadError(f"'{rel}' birden fazla dosyayla eşleşiyor: {', '.join(candidates[:8])}")
    return wanted


def _text_source(upload_id: str, rel: str) -> Path:
    """Bir dosya için okunacak metin kaynağını döndürür (önbellek varsa o).

    Args:
        upload_id: Kimlik.
        rel: Göreli yol.

    Returns:
        Path: Metin dosyası.

    Raises:
        UploadError: Dosya yoksa veya okunabilir değilse.
    """
    folder = upload_dir(upload_id)
    rel = resolve_path(upload_id, rel)
    target = _safe_child(folder / "files", rel)
    cache = _safe_child(folder / ".parsed", rel + ".txt")
    if cache.is_file():
        return cache
    if not target.is_file():
        raise UploadError(f"Dosya bulunamadı: {rel}")
    with target.open("rb") as fh:
        if looks_binary(fh.read(8192)):
            raise UploadError(f"'{rel}' ikili bir dosya; metin olarak okunamaz.")
    return target


def _decode_line(raw: bytes) -> str:
    """Tek satırı kodlama denemesiyle çözer.

    Args:
        raw: Satır baytları.

    Returns:
        str: Metin.
    """
    for enc in ("utf-8", "cp1254", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


# Gizli bilgi koruması: modele gidecek dosya içeriklerinde anahtar/belirteç/parolalar maskelenir, .env / *.pem / *.key /
# veritabanı dosyalarının içeriği hiç gönderilmez. main.py her istekte ayara (secret_guard) göre günceller.
REDACT_SECRETS: bool = True
SENSITIVE_PLACEHOLDER = "[Gizli bilgi içerebilecek dosya ({reason}); içeriği güvenlik nedeniyle modele gönderilmedi.]"


def _guard_text(rel: str, text: str) -> str:
    """Modele gidecek metni gizli bilgilere karşı korur.

    Args:
        rel: Dosya yolu.
        text: İçerik.

    Returns:
        str: Maskelenmiş içerik veya yer tutucu.
    """
    if not REDACT_SECRETS:
        return text
    from backend.services.security_guard import is_sensitive_filename, sanitize_text

    reason = is_sensitive_filename(rel)
    if reason:
        return SENSITIVE_PLACEHOLDER.format(reason=reason)
    return sanitize_text(text)


def read_file(upload_id: str, rel: str, start_line: int = 1, end_line: Optional[int] = None,
              max_chars: int = MAX_READ_CHARS) -> ReadResult:
    """Dosyayı satır aralığı olarak okur (en fazla 400 satır ve `max_chars` karakter).

    Args:
        upload_id: Kimlik.
        rel: Göreli yol.
        start_line: 1 tabanlı başlangıç satırı.
        end_line: Bitiş satırı (dahil). None ise başlangıçtan itibaren 200 satır.
        max_chars: Karakter bütçesi.

    Returns:
        ReadResult: Sonuç.

    Raises:
        UploadError: Dosya yoksa/ikiliyse.
    """
    rel = resolve_path(upload_id, rel)
    source = _text_source(upload_id, rel)
    start = max(1, int(start_line or 1))
    end = int(end_line) if end_line else start + READ_CHUNK_LINES - 1
    end = max(start, min(end, start + MAX_READ_LINES - 1))
    out: List[str] = []
    used = 0
    total = 0
    last_included = start - 1
    truncated_by_chars = False
    try:
        with source.open("rb") as fh:
            for lineno, raw in enumerate(fh, start=1):
                total = lineno
                if lineno < start or lineno > end or truncated_by_chars:
                    continue
                text = _decode_line(raw).rstrip("\r\n")
                if len(text) > 2000:
                    text = text[:2000] + " …[satır kısaltıldı]"
                if used + len(text) + 1 > max_chars and out:
                    truncated_by_chars = True
                    continue
                out.append(text)
                used += len(text) + 1
                last_included = lineno
    except OSError as exc:
        raise UploadError(f"Dosya okunamadı: {exc}") from exc
    next_start = last_included + 1 if last_included < total else None
    return ReadResult(path=rel, start_line=start, end_line=last_included, total_lines=total,
                      content=_guard_text(rel, "\n".join(out)),
                      truncated=next_start is not None, next_start=next_start)


def search(upload_id: str, query: str, max_results: int = 50, regex: bool = False,
           path_filter: str = "") -> Dict[str, Any]:
    """Yüklemedeki okunabilir dosyalarda metin arar.

    Args:
        upload_id: Kimlik.
        query: Aranacak ifade (büyük/küçük harf duyarsız).
        max_results: Azami sonuç.
        regex: True ise düzenli ifade olarak yorumlanır.
        path_filter: Yalnızca yolunda bu metin geçen dosyalar.

    Returns:
        Dict[str, Any]: `{query, results: [{path, line, text}], truncated, files_searched}`.

    Raises:
        UploadError: Sorgu geçersizse.
    """
    query = (query or "").strip()
    if not query:
        raise UploadError("Arama ifadesi boş olamaz.")
    try:
        pattern = re.compile(query if regex else re.escape(query), re.IGNORECASE)
    except re.error as exc:
        raise UploadError(f"Geçersiz düzenli ifade: {exc}") from exc
    meta = load_meta(upload_id)
    results: List[Dict[str, Any]] = []
    searched = 0
    for f in meta.get("files", []):
        if not f.get("readable") or (path_filter and path_filter.lower() not in f["path"].lower()):
            continue
        try:
            source = _text_source(upload_id, f["path"])
        except UploadError:
            continue
        searched += 1
        try:
            with source.open("rb") as fh:
                for lineno, raw in enumerate(fh, start=1):
                    text = _decode_line(raw)
                    if pattern.search(text):
                        results.append({"path": f["path"], "line": lineno,
                                        "text": _guard_text(f["path"], text.strip())[:240]})
                        if len(results) >= max_results:
                            return {"query": query, "results": results, "truncated": True, "files_searched": searched}
        except OSError:
            continue
    return {"query": query, "results": results, "truncated": False, "files_searched": searched}


def _format_size(n: int) -> str:
    """Bayt sayısını okunabilir biçime çevirir.

    Args:
        n: Bayt.

    Returns:
        str: Örn. `12.4 KB`.
    """
    if n < 1024:
        return f"{n} B"
    if n < 1048576:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1048576:.1f} MB"


def render_tree(files: List[Dict[str, Any]], max_entries: int = MAX_TREE_ENTRIES) -> Tuple[str, int]:
    """Dosya indeksini girintili ağaç metnine çevirir.

    Args:
        files: Dosya indeksi.
        max_entries: Gösterilecek azami dosya.

    Returns:
        Tuple[str, int]: (ağaç metni, gösterilmeyen dosya sayısı).
    """
    lines: List[str] = []
    shown_dirs: set[str] = set()
    ordered = sorted(files, key=lambda f: (f["path"].count("/"), f["path"].lower()))[:max_entries]
    for f in sorted(ordered, key=lambda f: f["path"].lower()):
        parts = f["path"].split("/")
        for depth in range(len(parts) - 1):
            d = "/".join(parts[: depth + 1])
            if d not in shown_dirs:
                shown_dirs.add(d)
                lines.append(f"{'  ' * depth}{parts[depth]}/")
        extra = f", {f['lines']} satır" if f.get("lines") else ""
        flag = "" if f.get("readable") else " [ikili/okunamaz]"
        lines.append(f"{'  ' * (len(parts) - 1)}{parts[-1]} ({_format_size(int(f['size']))}{extra}){flag}")
    return "\n".join(lines), max(0, len(files) - len(ordered))


def build_manifest(upload_id: str, budget_chars: int) -> str:
    """LLM istemine eklenecek kompakt manifesti oluşturur (ham içerik YOK).

    Args:
        upload_id: Kimlik.
        budget_chars: Bu manifest için karakter bütçesi.

    Returns:
        str: Manifest metni.
    """
    try:
        meta = load_meta(upload_id)
    except UploadError as exc:
        return f"[Yükleme {upload_id}: {exc}]"
    files = meta.get("files", [])
    header = [
        f"### Yüklenen {'proje arşivi' if meta.get('type') == 'archive' else 'dosya'}: {meta['name']}",
        f"upload_id: {upload_id}",
        f"Özet: {meta.get('file_count', 0)} dosya ({meta.get('readable_count', 0)} okunabilir), "
        f"toplam ~{meta.get('total_lines', 0)} satır, orijinal boyut {_format_size(int(meta.get('original_size', 0)))}.",
    ]
    if meta.get("entry_points"):
        header.append("Olası giriş noktaları: " + ", ".join(meta["entry_points"]))
    if meta.get("manifests"):
        header.append("Proje/bağımlılık dosyaları: " + ", ".join(meta["manifests"]))
    if meta.get("warnings"):
        header.append("Uyarılar: " + " | ".join(meta["warnings"][:3]))
    head = "\n".join(header)
    note = ("Not: Bağlam bütçesine sığan dosyaların içeriği aşağıda verilmiştir. Diğer dosyalar veya kırpılan "
            "kısımlar için `workspace__read_file` (upload_id, path, start_line, end_line) ve `workspace__search` "
            "araçlarını kullan. Kullanıcıya dosyaları göremediğini söyleme: eldeki içerikle yanıt ver, gerekirse "
            "hangi dosyaya henüz bakamadığını belirt. Kullanıcı bu projede değişiklik yapılmasını ve güncellenmiş "
            "dosyaları isterse, değişiklikleri açıklayabilir ve ona Agentic moda geçip aynı isteği göndermesini "
            "önerebilirsin: Agentic mod değişiklikleri dosyalara uygulayıp güncellenmiş ZIP'i verir.")
    max_entries = MAX_TREE_ENTRIES
    while True:
        tree, hidden = render_tree(files, max_entries)
        more = f"\n… ve {hidden} dosya daha (workspace__search ile bulunabilir)" if hidden else ""
        text = f"{head}\nDizin ağacı:\n{tree}{more}\n{note}"
        if len(text) <= budget_chars or max_entries <= 10:
            return text[:budget_chars] if len(text) > budget_chars else text
        max_entries = max(10, max_entries // 2)


def find_mentioned_files(upload_id: str, message: str, limit: int = 3) -> List[str]:
    """Kullanıcı mesajında adı veya yolu geçen dosyaları bulur (araç desteği olmayan modeller için).

    Args:
        upload_id: Kimlik.
        message: Kullanıcı mesajı.
        limit: Azami dosya.

    Returns:
        List[str]: Göreli yollar.
    """
    try:
        meta = load_meta(upload_id)
    except UploadError:
        return []
    text = message.lower()
    found: List[str] = []
    names: Dict[str, List[str]] = {}
    for f in meta.get("files", []):
        if f.get("readable"):
            names.setdefault(PurePosixPath(f["path"]).name.lower(), []).append(f["path"])
    for f in sorted(meta.get("files", []), key=lambda x: -len(x["path"])):
        if f.get("readable") and f["path"].lower() in text and f["path"] not in found:
            found.append(f["path"])
    for base, paths in names.items():
        if len(found) >= limit:
            break
        if len(base) >= 4 and re.search(rf"(?<![\w./-]){re.escape(base)}(?![\w-])", text) and len(paths) == 1 and paths[0] not in found:
            found.append(paths[0])
    return found[:limit]


def read_text_head(upload_id: str, rel: str, max_chars: int) -> Tuple[str, int, bool]:
    """Dosyanın başından en fazla `max_chars` karakter okur (satır sınırında keser).

    Args:
        upload_id: Kimlik.
        rel: Göreli yol.
        max_chars: Karakter sınırı.

    Returns:
        Tuple[str, int, bool]: (metin, toplam satır, kırpıldı mı).

    Raises:
        UploadError: Dosya yoksa/ikiliyse.
    """
    source = _text_source(upload_id, resolve_path(upload_id, rel))
    out: List[str] = []
    used = 0
    total = 0
    truncated = False
    try:
        with source.open("rb") as fh:
            for total, raw in enumerate(fh, start=1):
                if truncated:
                    continue
                text = _decode_line(raw).rstrip("\r\n")
                if len(text) > 2000:
                    text = text[:2000] + " …[satır kısaltıldı]"
                if used + len(text) + 1 > max_chars:
                    truncated = True
                    continue
                out.append(text)
                used += len(text) + 1
    except OSError as exc:
        raise UploadError(f"Dosya okunamadı: {exc}") from exc
    return _guard_text(rel, "\n".join(out)), total, truncated


def _candidate_files(meta: Dict[str, Any], mentioned: List[str]) -> List[Tuple[str, bool]]:
    """İçeriği bağlama eklenecek dosyaları öncelik sırasıyla döndürür.

    Öncelik: mesajda adı geçenler → giriş noktaları → proje/bağımlılık dosyaları ve README →
    kalan okunabilir dosyalar (sığdan derine, küçükten büyüğe).

    Args:
        meta: Yükleme meta verisi.
        mentioned: Mesajda geçen dosyalar.

    Returns:
        List[Tuple[str, bool]]: (yol, öncelikli mi).
    """
    readable = {f["path"]: f for f in meta.get("files", []) if f.get("readable")}
    order: List[Tuple[str, bool]] = []
    seen: set[str] = set()
    for group, priority in ((mentioned, True), (meta.get("entry_points", []), True), (meta.get("manifests", []), True)):
        for rel in group:
            if rel in readable and rel not in seen:
                order.append((rel, priority))
                seen.add(rel)
    rest = sorted((f for p, f in readable.items() if p not in seen),
                  key=lambda f: (f["path"].count("/"), int(f.get("size") or 0), f["path"]))
    order.extend((f["path"], False) for f in rest)
    return order


def build_attachment_context(upload_ids: List[str], message: str, budget_chars: int = MAX_ATTACH_CHARS) -> Tuple[str, List[str]]:
    """Mesaja eklenecek bağlamı katı bir karakter bütçesiyle oluşturur.

    Sıra: (1) her yükleme için kompakt manifest (bütçenin en fazla %30'u), (2) bütçe dolana kadar dosya
    içerikleri: önce mesajda adı geçen dosyalar, giriş noktaları ve proje dosyaları (sığmazsa ilk kısmı +
    kırpma notu), sonra diğer dosyalar (yalnızca tamamı sığıyorsa). Kalanlar araçla okunur.

    Args:
        upload_ids: Etkin yüklemeler (yeniden eskiye).
        message: Kullanıcı mesajı.
        budget_chars: Toplam karakter bütçesi.

    Returns:
        Tuple[str, List[str]]: (bağlam metni, uyarılar).
    """
    parts: List[str] = []
    notes: List[str] = []
    valid: List[Tuple[str, Dict[str, Any]]] = []
    for uid in upload_ids:
        try:
            valid.append((uid, load_meta(uid)))
        except UploadError:
            notes.append(f"{uid} diskten silinmiş; bağlama eklenmedi.")
    if not valid:
        return "", notes
    remaining = budget_chars
    per_manifest = max(1200, int(budget_chars * 0.30) // len(valid))
    for uid, _meta in valid:
        manifest = build_manifest(uid, min(per_manifest, remaining))
        parts.append(manifest)
        remaining -= len(manifest) + 2
    included = 0
    candidates_total = 0
    for uid, meta in valid:
        candidates = _candidate_files(meta, find_mentioned_files(uid, message))
        candidates_total += len(candidates)
        for rel, priority in candidates:
            if remaining < 800:
                break
            header = f"#### {rel} (upload_id {uid})"
            cap = min(remaining - len(header) - 220, 15000 if priority else 8000)
            if cap < 300:
                continue
            try:
                text, total, truncated = read_text_head(uid, rel, cap)
            except UploadError as exc:
                notes.append(str(exc))
                continue
            if truncated and not priority:
                continue  # Öncelikli olmayan dosyalar yalnızca tamamen sığıyorsa eklenir.
            tail = ""
            if truncated:
                shown = text.count("\n") + 1
                tail = (f"\n[KIRPILDI: {total} satırın 1-{shown} arası gösterildi. Devamı için "
                        f"workspace__read_file(upload_id=\"{uid}\", path=\"{rel}\", start_line={shown + 1}).]")
            block = f"{header} — {total} satır\n```\n{text}\n```{tail}"
            parts.append(block)
            remaining -= len(block) + 2
            included += 1
    if candidates_total > included:
        parts.append(f"[İçeriği eklenen dosya: {included}/{candidates_total}. Diğerleri için workspace__read_file / "
                     "workspace__search kullan.]")
    text = "\n\n".join(parts)
    if len(text) > budget_chars:
        text = text[:budget_chars] + "\n[bağlam bütçesi nedeniyle kesildi]"
    return text, notes


# ---------------------------------------------------------------------------
# LLM araçları
# ---------------------------------------------------------------------------

WORKSPACE_TOOLS: List[Dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "workspace__read_file",
        "description": "Kullanıcının yüklediği dosya/projeden bir dosyanın belirli satır aralığını okur "
                       "(en fazla 200-400 satır). Büyük dosyaları parça parça oku.",
        "parameters": {"type": "object", "properties": {
            "upload_id": {"type": "string", "description": "Manifestteki upload_id"},
            "path": {"type": "string", "description": "Dizin ağacındaki göreli yol"},
            "start_line": {"type": "integer", "description": "1 tabanlı başlangıç satırı", "default": 1},
            "end_line": {"type": "integer", "description": "Bitiş satırı (dahil)"}},
            "required": ["upload_id", "path"]}}},
    {"type": "function", "function": {
        "name": "workspace__search",
        "description": "Yüklenen projedeki tüm okunabilir dosyalarda metin arar; yol ve satır numarası döndürür.",
        "parameters": {"type": "object", "properties": {
            "upload_id": {"type": "string"},
            "query": {"type": "string", "description": "Aranacak ifade (büyük/küçük harf duyarsız)"},
            "path_filter": {"type": "string", "description": "Opsiyonel: yalnızca yolunda bu metin geçen dosyalar"}},
            "required": ["upload_id", "query"]}}},
    {"type": "function", "function": {
        "name": "workspace__list_files",
        "description": "Yüklemedeki dosyaları (yol, boyut, satır) listeler; opsiyonel alt klasör filtresiyle.",
        "parameters": {"type": "object", "properties": {
            "upload_id": {"type": "string"},
            "prefix": {"type": "string", "description": "Opsiyonel klasör öneki, örn. 'src/'"}},
            "required": ["upload_id"]}}},
]


def execute_tool(name: str, args: Dict[str, Any], allowed_ids: List[str]) -> Dict[str, Any]:
    """`workspace__*` araç çağrısını çalıştırır; yalnızca bu sohbetin yüklemelerine erişilir.

    Args:
        name: Araç adı.
        args: Argümanlar.
        allowed_ids: Bu sohbette etkin yüklemeler.

    Returns:
        Dict[str, Any]: `{"result": str, "is_error": bool}`.
    """
    try:
        uid = str(args.get("upload_id") or (allowed_ids[0] if len(allowed_ids) == 1 else ""))
        if uid not in allowed_ids:
            return {"result": f"Bu sohbette '{uid}' kimlikli yükleme yok. Geçerli: {', '.join(allowed_ids) or '-'}",
                    "is_error": True}
        if name == "workspace__read_file":
            res = read_file(uid, str(args.get("path") or ""), int(args.get("start_line") or 1),
                            int(args["end_line"]) if args.get("end_line") else None)
            footer = (f"\n[satır {res.start_line}-{res.end_line} / {res.total_lines}"
                      + (f"; devamı için start_line={res.next_start}]" if res.next_start else "; dosya sonu]"))
            numbered = "\n".join(f"{i:>5}| {line}" for i, line in enumerate(res.content.split("\n"), start=res.start_line))
            return {"result": f"{res.path}\n{numbered}{footer}", "is_error": False}
        if name == "workspace__search":
            res = search(uid, str(args.get("query") or ""), 40, False, str(args.get("path_filter") or ""))
            if not res["results"]:
                return {"result": f"'{res['query']}' için sonuç yok ({res['files_searched']} dosya tarandı).", "is_error": False}
            lines = [f"{r['path']}:{r['line']}: {r['text']}" for r in res["results"]]
            more = "\n[sonuçlar 40 ile sınırlandı]" if res["truncated"] else ""
            return {"result": "\n".join(lines) + more, "is_error": False}
        if name == "workspace__list_files":
            prefix = str(args.get("prefix") or "").lstrip("/")
            files = [f for f in load_meta(uid).get("files", []) if f["path"].startswith(prefix)]
            tree, hidden = render_tree(files, 400)
            return {"result": (tree or "(dosya yok)") + (f"\n… {hidden} dosya daha" if hidden else ""), "is_error": False}
        return {"result": f"Bilinmeyen araç: {name}", "is_error": True}
    except UploadError as exc:
        return {"result": str(exc), "is_error": True}
    except (TypeError, ValueError) as exc:
        return {"result": f"Geçersiz argüman: {exc}", "is_error": True}
