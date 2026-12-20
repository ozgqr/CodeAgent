# FILE: backend/services/file_parser.py
"""Modüler dosya ayrıştırıcı servisi.

Karmaşık dosyalardan ikili baytlarda çökmeden yapılandırılmış metin çıkarır:
- Belgeler: PDF (PyMuPDF, yoksa pypdf), DOCX (python-docx), XLSX (openpyxl → Markdown tablo), CSV/TSV
- Yapısal/kod: JSON, YAML, XML, SQL, IPYNB (markdown + kod hücreleri, büyük base64 çıktılar atlanır),
  HTML, CSS, JS/JSX/TS/TSX, PY, MD, TXT, SVG ve 60+ metin uzantısı
- Görseller: Türkçe/İngilizce OCR (pytesseract, opsiyonel)
- Arşivler: güvenli ZIP çıkarma (Zip Slip koruması, node_modules/.venv/.git/dist vb. atlanır)

Tüm sınırlar ortam değişkenleriyle yapılandırılabilir (bkz. `backend/.env.example`).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import shutil
import stat
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import backend.database as _db  # .env dosyasının yüklenmesini garanti eder

logger = logging.getLogger("ai_studio.file_parser")
_BACKEND_DIR: Path = _db.BACKEND_DIR


def _env_int(name: str, default: int) -> int:
    """Ortam değişkenini tam sayı olarak okur.

    Args:
        name: Değişken adı.
        default: Varsayılan değer.

    Returns:
        int: Değer (geçersizse varsayılan).
    """
    try:
        return int(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        logger.warning("%s is invalid, using default %s", name, default)
        return default


MAX_UPLOAD_SIZE_MB: int = _env_int("MAX_UPLOAD_SIZE_MB", 100)
MAX_UPLOAD_BYTES: int = MAX_UPLOAD_SIZE_MB * 1024 * 1024
MAX_ARCHIVE_MEMBER_MB: int = _env_int("MAX_ARCHIVE_MEMBER_MB", 50)
MAX_ARCHIVE_TOTAL_MB: int = _env_int("MAX_ARCHIVE_TOTAL_MB", 1024)
MAX_ARCHIVE_FILES: int = _env_int("MAX_ARCHIVE_FILES", 20000)
MAX_PARSE_CHARS: int = _env_int("MAX_PARSE_CHARS", 5_000_000)
XLSX_MAX_ROWS: int = _env_int("XLSX_MAX_ROWS", 500)
CSV_MAX_ROWS: int = _env_int("CSV_MAX_ROWS", 500)
COPY_CHUNK: int = 1024 * 1024

ENCODINGS: Tuple[str, ...] = ("utf-8", "utf-8-sig", "cp1254", "latin-1")
SKIP_DIRS: frozenset[str] = frozenset({
    "node_modules", ".venv", "venv", "env", "__pycache__", ".git", "dist", "build", ".next", ".nuxt",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".vscode", ".gradle", "target", ".tox",
    "__MACOSX", ".DS_Store", "coverage", ".turbo", ".parcel-cache", "bower_components",
})

TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".txt", ".md", ".markdown", ".rst", ".log", ".jsonl", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts",
    ".tsx", ".vue", ".svelte", ".java", ".kt", ".kts", ".scala", ".groovy", ".c", ".h", ".cpp", ".cc", ".hpp",
    ".cs", ".go", ".rs", ".rb", ".php", ".pl", ".lua", ".r", ".m", ".swift", ".dart", ".sql", ".sh", ".bash",
    ".zsh", ".ps1", ".bat", ".cmd", ".dockerfile", ".gradle", ".proto", ".graphql", ".gql", ".tex", ".bib",
    ".svg", ".makefile", ".cmake", ".tf", ".hcl", ".ex", ".exs", ".erl", ".hs", ".clj", ".elm", ".nim", ".zig",
    ".sol", ".vb", ".fs", ".asm", ".properties", ".gitignore", ".editorconfig", ".lock", ".xml", ".yaml",
    ".yml", ".json", ".csv", ".tsv", ".prisma", ".astro", ".mdx", ".http", ".rest",
})
SPECIAL_TEXT_NAMES: frozenset[str] = frozenset({
    "dockerfile", "makefile", "readme", "license", "procfile", "gemfile", "rakefile", "jenkinsfile",
    ".gitignore", ".dockerignore", ".env.example", ".prettierrc", ".eslintrc", ".babelrc", ".npmrc",
})
DOCUMENT_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".xlsx", ".xlsm", ".ipynb"})
IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"})
ARCHIVE_EXTENSIONS: frozenset[str] = frozenset({".zip"})


class ParseError(Exception):
    """Dosya ayrıştırılamadığında veya bir güvenlik/boyut sınırı aşıldığında fırlatılır."""


@dataclass
class ParsedDocument:
    """Ayrıştırma sonucu."""

    text: str
    kind: str  # text | document | image | binary
    format: str
    warnings: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------

def decode_bytes(data: bytes) -> str:
    """Baytları sırayla utf-8, utf-8-sig, cp1254 ve latin-1 ile çözer.

    Args:
        data: Ham baytlar.

    Returns:
        str: Metin.
    """
    for enc in ENCODINGS:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def looks_binary(sample: bytes) -> bool:
    """Bir bayt örneğinin ikili veri olup olmadığını sezgisel olarak belirler.

    Args:
        sample: İlk birkaç KB.

    Returns:
        bool: İkiliyse True.
    """
    try:
        if not sample:
            return False
        if b"\x00" in sample:
            return True
        control = sum(1 for b in sample if b < 9 or 13 < b < 32)
        return control / len(sample) > 0.10
    except TypeError:
        return True


def classify(filename: str) -> str:
    """Dosya adından kategori belirler.

    Args:
        filename: Dosya adı veya göreli yol.

    Returns:
        str: archive | document | image | text | unknown
    """
    try:
        path = PurePosixPath(filename.replace("\\", "/"))
        suffix = path.suffix.lower()
        if suffix in ARCHIVE_EXTENSIONS:
            return "archive"
        if suffix in DOCUMENT_EXTENSIONS:
            return "document"
        if suffix in IMAGE_EXTENSIONS:
            return "image"
        if suffix in TEXT_EXTENSIONS or path.name.lower() in SPECIAL_TEXT_NAMES:
            return "text"
        return "unknown"
    except Exception:
        return "unknown"


def _md_cell(value: Any) -> str:
    """Bir değeri Markdown tablo hücresine uygun hale getirir.

    Args:
        value: Hücre değeri.

    Returns:
        str: Kaçışlı metin.
    """
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text[:200]


def rows_to_markdown(rows: List[List[Any]], max_rows: int) -> Tuple[str, bool]:
    """Satır listesini Markdown tabloya çevirir (ilk satır başlık).

    Args:
        rows: Hücre satırları.
        max_rows: Gösterilecek azami veri satırı.

    Returns:
        Tuple[str, bool]: (tablo, kırpıldı mı)
    """
    try:
        rows = [r for r in rows if any(c not in (None, "") for c in r)]
        if not rows:
            return "(boş)", False
        width = max(len(r) for r in rows)
        norm = [list(r) + [""] * (width - len(r)) for r in rows]
        header = [_md_cell(c) or f"Sütun {i + 1}" for i, c in enumerate(norm[0])]
        body = norm[1:]
        truncated = len(body) > max_rows
        lines = ["| " + " | ".join(header) + " |", "|" + "---|" * width]
        for row in body[:max_rows]:
            lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
        if truncated:
            lines.append(f"\n_… {len(body) - max_rows} satır daha (toplam {len(body)} veri satırı)_")
        return "\n".join(lines), truncated
    except Exception as exc:
        logger.error("Markdown table error: %s", exc)
        return "(tablo oluşturulamadı)", False


# ---------------------------------------------------------------------------
# Biçime özel ayrıştırıcılar
# ---------------------------------------------------------------------------

def parse_pdf(data: bytes) -> ParsedDocument:
    """PDF metnini sayfa başlıklarıyla çıkarır (PyMuPDF, yoksa pypdf).

    Args:
        data: PDF baytları.

    Returns:
        ParsedDocument: Sonuç.

    Raises:
        ParseError: Hiçbir PDF kütüphanesi okuyamazsa.
    """
    pages: List[str] = []
    try:
        import fitz  # type: ignore[import-untyped]
        with fitz.open(stream=data, filetype="pdf") as doc:
            for i, page in enumerate(doc, start=1):
                text = page.get_text("text").strip()
                if text:
                    pages.append(f"--- Sayfa {i} ---\n{text}")
            count = doc.page_count
        return ParsedDocument("\n\n".join(pages), "document", "pdf", metadata={"pages": count})
    except ImportError:
        pass
    except Exception as exc:
        logger.warning("PyMuPDF could not read it, trying pypdf: %s", exc)
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
        reader = PdfReader(io.BytesIO(data))
        for i, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(f"--- Sayfa {i} ---\n{text}")
        return ParsedDocument("\n\n".join(pages), "document", "pdf", metadata={"pages": len(reader.pages)})
    except ImportError as exc:
        raise ParseError("PDF için pymupdf veya pypdf kurulu olmalı.") from exc
    except Exception as exc:
        raise ParseError(f"PDF okunamadı: {exc}") from exc


def parse_docx(data: bytes) -> ParsedDocument:
    """DOCX paragraflarını (başlıklar Markdown'a çevrilerek) ve tablolarını çıkarır.

    Args:
        data: DOCX baytları.

    Returns:
        ParsedDocument: Sonuç.

    Raises:
        ParseError: Dosya okunamazsa.
    """
    try:
        import docx  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ParseError("DOCX için python-docx kurulu olmalı.") from exc
    try:
        document = docx.Document(io.BytesIO(data))
        lines: List[str] = []
        for p in document.paragraphs:
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            match = re.match(r"Heading (\d)", style)
            lines.append(("#" * int(match.group(1)) + " " + text) if match else text)
        for t_index, table in enumerate(document.tables, start=1):
            rows = [[cell.text for cell in row.cells] for row in table.rows]
            md, _ = rows_to_markdown(rows, CSV_MAX_ROWS)
            lines.append(f"\n### Tablo {t_index}\n{md}")
        return ParsedDocument("\n".join(lines), "document", "docx",
                              metadata={"paragraphs": len(document.paragraphs), "tables": len(document.tables)})
    except Exception as exc:
        raise ParseError(f"DOCX okunamadı: {exc}") from exc


def parse_xlsx(data: bytes) -> ParsedDocument:
    """XLSX çalışma kitabının her sayfasını Markdown tabloya çevirir (salt okunur, hesaplanmış değerler).

    Args:
        data: XLSX baytları.

    Returns:
        ParsedDocument: Sonuç.

    Raises:
        ParseError: Dosya okunamazsa.
    """
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ParseError("XLSX için openpyxl kurulu olmalı (pip install openpyxl).") from exc
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        parts: List[str] = []
        warnings: List[str] = []
        sheets: List[Dict[str, Any]] = []
        for ws in wb.worksheets:
            rows: List[List[Any]] = []
            total = 0
            for row in ws.iter_rows(values_only=True):
                total += 1
                if len(rows) <= XLSX_MAX_ROWS:
                    rows.append(list(row))
            md, truncated = rows_to_markdown(rows, XLSX_MAX_ROWS)
            if truncated or total > XLSX_MAX_ROWS + 1:
                warnings.append(f"'{ws.title}' sayfası {XLSX_MAX_ROWS} satırla sınırlandı (toplam {total}).")
            sheets.append({"name": ws.title, "rows": total, "columns": ws.max_column or 0})
            parts.append(f"## Sayfa: {ws.title}  ({total} satır × {ws.max_column or 0} sütun)\n\n{md}")
        wb.close()
        return ParsedDocument("\n\n".join(parts), "document", "xlsx", warnings, {"sheets": sheets})
    except Exception as exc:
        raise ParseError(f"XLSX okunamadı: {exc}") from exc


def parse_csv(data: bytes, delimiter: Optional[str] = None) -> ParsedDocument:
    """CSV/TSV dosyasını Markdown tabloya çevirir (ayırıcı otomatik algılanır).

    Args:
        data: Dosya baytları.
        delimiter: Zorunlu ayırıcı (None ise algılanır).

    Returns:
        ParsedDocument: Sonuç.
    """
    text = decode_bytes(data)
    try:
        if delimiter is None:
            try:
                delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        rows: List[List[Any]] = []
        total = 0
        for row in reader:
            total += 1
            if len(rows) <= CSV_MAX_ROWS:
                rows.append(row)
        md, truncated = rows_to_markdown(rows, CSV_MAX_ROWS)
        header = f"CSV: {max(0, total - 1)} veri satırı, ayırıcı {delimiter!r}\n\n"
        return ParsedDocument(header + md, "text", "csv",
                              [f"İlk {CSV_MAX_ROWS} satır gösteriliyor."] if truncated else [], {"rows": total})
    except Exception as exc:
        logger.warning("CSV table conversion failed, using plain text: %s", exc)
        return ParsedDocument(text, "text", "csv", [f"Tabloya çevrilemedi: {exc}"])


def parse_json(data: bytes) -> ParsedDocument:
    """JSON'u doğrular ve okunabilir girintiyle döndürür (geçersizse ham metin).

    Args:
        data: JSON baytları.

    Returns:
        ParsedDocument: Sonuç.
    """
    text = decode_bytes(data)
    try:
        if len(text) > 2_000_000:
            return ParsedDocument(text, "text", "json", ["Büyük JSON yeniden biçimlendirilmedi."])
        value = json.loads(text)
        meta: Dict[str, Any] = {"type": type(value).__name__}
        if isinstance(value, dict):
            meta["keys"] = list(value.keys())[:50]
        elif isinstance(value, list):
            meta["length"] = len(value)
        return ParsedDocument(json.dumps(value, ensure_ascii=False, indent=2), "text", "json", metadata=meta)
    except json.JSONDecodeError as exc:
        return ParsedDocument(text, "text", "json", [f"Geçersiz JSON (satır {exc.lineno}): {exc.msg}"])


def parse_yaml(data: bytes) -> ParsedDocument:
    """YAML'ı doğrular; metni olduğu gibi döndürür (yorumlar korunur).

    Args:
        data: YAML baytları.

    Returns:
        ParsedDocument: Sonuç.
    """
    text = decode_bytes(data)
    warnings: List[str] = []
    try:
        import yaml  # type: ignore[import-untyped]
        try:
            docs = list(yaml.safe_load_all(text))
            meta: Dict[str, Any] = {"documents": len(docs)}
        except yaml.YAMLError as exc:
            warnings.append(f"YAML sözdizimi hatası: {str(exc).splitlines()[0]}")
            meta = {}
    except ImportError:
        meta = {}
    return ParsedDocument(text, "text", "yaml", warnings, meta)


def parse_xml(data: bytes) -> ParsedDocument:
    """XML'i iyi biçimlilik açısından doğrular ve metni döndürür (XXE'ye karşı entity çözülmez).

    Args:
        data: XML baytları.

    Returns:
        ParsedDocument: Sonuç.
    """
    text = decode_bytes(data)
    warnings: List[str] = []
    meta: Dict[str, Any] = {}
    try:
        if "<!ENTITY" in text[:20000]:
            warnings.append("DTD/ENTITY tanımı içeriyor; güvenlik nedeniyle doğrulanmadı.")
        else:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(text.encode("utf-8"))
            meta = {"root": root.tag, "children": len(list(root))}
    except Exception as exc:
        warnings.append(f"XML ayrıştırılamadı: {exc}")
    return ParsedDocument(text, "text", "xml", warnings, meta)


def parse_ipynb(data: bytes) -> ParsedDocument:
    """Jupyter defterinden markdown ve kod hücrelerini çıkarır; görsel/base64 çıktıları atlar.

    Args:
        data: .ipynb baytları.

    Returns:
        ParsedDocument: Sonuç.

    Raises:
        ParseError: JSON geçersizse.
    """
    try:
        nb = json.loads(decode_bytes(data))
    except json.JSONDecodeError as exc:
        raise ParseError(f"Geçersiz .ipynb: {exc.msg}") from exc
    try:
        lang = ((nb.get("metadata") or {}).get("kernelspec") or {}).get("language") or "python"
        parts: List[str] = []
        skipped = 0
        cells = nb.get("cells") or []
        for i, cell in enumerate(cells, start=1):
            src = cell.get("source") or ""
            src = "".join(src) if isinstance(src, list) else str(src)
            ctype = cell.get("cell_type")
            if ctype == "markdown":
                parts.append(f"<!-- hücre {i}: markdown -->\n{src.strip()}")
            elif ctype == "code":
                parts.append(f"<!-- hücre {i}: kod -->\n```{lang}\n{src.rstrip()}\n```")
                outs: List[str] = []
                for out in cell.get("outputs") or []:
                    if out.get("output_type") == "stream":
                        t = out.get("text") or ""
                        outs.append("".join(t) if isinstance(t, list) else str(t))
                    elif out.get("output_type") in ("execute_result", "display_data"):
                        payload = out.get("data") or {}
                        if "text/plain" in payload:
                            t = payload["text/plain"]
                            outs.append("".join(t) if isinstance(t, list) else str(t))
                        if any(k.startswith("image/") for k in payload):
                            skipped += 1
                            outs.append("[görsel çıktı atlandı]")
                    elif out.get("output_type") == "error":
                        outs.append(f"{out.get('ename')}: {out.get('evalue')}")
                joined = "\n".join(outs).strip()
                if joined:
                    if len(joined) > 2000:
                        joined = joined[:2000] + "\n… (çıktı kısaltıldı)"
                    parts.append(f"Çıktı:\n```\n{joined}\n```")
        warnings = [f"{skipped} görsel/base64 çıktı atlandı."] if skipped else []
        return ParsedDocument("\n\n".join(parts), "document", "ipynb", warnings, {"cells": len(cells), "language": lang})
    except Exception as exc:
        raise ParseError(f".ipynb işlenemedi: {exc}") from exc


def parse_image(data: bytes) -> ParsedDocument:
    """Görselden Türkçe+İngilizce OCR yapar; OCR yoksa yalnızca meta veri döndürür.

    Args:
        data: Görsel baytları.

    Returns:
        ParsedDocument: Sonuç (OCR yoksa uyarılı ve boş metinli).
    """
    meta: Dict[str, Any] = {}
    try:
        from PIL import Image
        image = Image.open(io.BytesIO(data))
        meta = {"width": image.width, "height": image.height, "mode": image.mode}
    except Exception as exc:
        logger.info("Could not open image: %s", exc)
        return ParsedDocument("", "image", "image", ["Görsel açılamadı (bozuk veya desteklenmeyen biçim)."])
    try:
        import pytesseract  # type: ignore[import-untyped]
        img = image if image.mode in ("RGB", "L") else image.convert("RGB")
        try:
            text = pytesseract.image_to_string(img, lang="tur+eng").strip()
        except pytesseract.TesseractError:
            text = pytesseract.image_to_string(img, lang="eng").strip()
        return ParsedDocument(text, "image", "image", [] if text else ["Görselde metin bulunamadı."], meta)
    except ImportError:
        return ParsedDocument("", "image", "image", ["OCR için pytesseract kurulu değil."], meta)
    except Exception as exc:
        return ParsedDocument("", "image", "image", [f"OCR kullanılamadı: {exc}"], meta)


_PARSERS: Dict[str, Callable[[bytes], ParsedDocument]] = {
    ".pdf": parse_pdf, ".docx": parse_docx, ".xlsx": parse_xlsx, ".xlsm": parse_xlsx, ".ipynb": parse_ipynb,
    ".csv": parse_csv, ".tsv": lambda d: parse_csv(d, "\t"), ".json": parse_json, ".yaml": parse_yaml,
    ".yml": parse_yaml, ".xml": parse_xml,
}


def parse_bytes(filename: str, data: bytes) -> ParsedDocument:
    """Dosya içeriğini biçimine göre ayrıştırır. İkili/bilinmeyen biçimlerde çökmez.

    Args:
        filename: Dosya adı (uzantı için).
        data: İçerik.

    Returns:
        ParsedDocument: Sonuç. İkili dosyalar için `kind="binary"` ve boş metin.

    Raises:
        ParseError: Belge biçimi bozuksa (pdf/docx/xlsx/ipynb).
    """
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    category = classify(filename)
    if suffix in _PARSERS:
        doc = _PARSERS[suffix](data)
    elif category == "image":
        doc = parse_image(data)
    elif category == "text":
        doc = ParsedDocument(decode_bytes(data), "text", suffix.lstrip(".") or "text")
    elif category == "archive":
        return ParsedDocument("", "binary", "zip", ["Arşiv içeriği ayrı klasöre çıkarılır."])
    elif looks_binary(data[:8192]):
        return ParsedDocument("", "binary", suffix.lstrip(".") or "bin", ["İkili dosya; metin çıkarılmadı."])
    else:
        doc = ParsedDocument(decode_bytes(data), "text", suffix.lstrip(".") or "text", ["Bilinmeyen uzantı metin olarak okundu."])
    if len(doc.text) > MAX_PARSE_CHARS:
        doc.warnings.append(f"Metin {MAX_PARSE_CHARS:,} karakterle sınırlandı.")
        doc.text = doc.text[:MAX_PARSE_CHARS]
    return doc


def parse_path(path: Path, display_name: Optional[str] = None) -> ParsedDocument:
    """Diskteki bir dosyayı ayrıştırır.

    Args:
        path: Dosya yolu.
        display_name: Uzantı tespiti için kullanılacak ad (varsayılan dosya adı).

    Returns:
        ParsedDocument: Sonuç.

    Raises:
        ParseError: Okuma veya ayrıştırma hatasında.
    """
    try:
        size = path.stat().st_size
        name = display_name or path.name
        if classify(name) in ("text", "unknown") and PurePosixPath(name).suffix.lower() not in _PARSERS:
            # Düz metin: büyük dosyalarda tamamını belleğe almadan baştan kırp.
            with path.open("rb") as fh:
                head = fh.read(min(size, MAX_PARSE_CHARS * 2))
            return parse_bytes(name, head)
        return parse_bytes(name, path.read_bytes())
    except ParseError:
        raise
    except OSError as exc:
        raise ParseError(f"Dosya okunamadı: {exc}") from exc


# ---------------------------------------------------------------------------
# Güvenli ZIP çıkarma
# ---------------------------------------------------------------------------

def safe_member_path(name: str) -> Optional[str]:
    """Arşiv üyesi adını güvenli göreli POSIX yola çevirir (Zip Slip koruması).

    Args:
        name: Arşivdeki ad.

    Returns:
        Optional[str]: Güvenli yol; mutlak, sürücü harfli veya `..` içerenler için None.
    """
    try:
        raw = name.replace("\\", "/")
        if raw.startswith("/") or re.match(r"^[a-zA-Z]:", raw):
            return None
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            return None
        if any(re.search(r'[<>:"|?*\x00-\x1f]', p) for p in parts):
            return None
        return "/".join(parts)
    except Exception:
        return None


def should_skip(rel_path: str) -> bool:
    """Yolun atlanacak klasörlerden (node_modules, .venv, .git, dist…) geçip geçmediğini söyler.

    Args:
        rel_path: Göreli yol.

    Returns:
        bool: Atlanacaksa True.
    """
    return any(part in SKIP_DIRS for part in rel_path.split("/"))


@dataclass
class ExtractReport:
    """ZIP çıkarma raporu."""

    extracted: List[str] = field(default_factory=list)
    skipped_dirs: Dict[str, int] = field(default_factory=dict)
    rejected: List[str] = field(default_factory=list)
    too_large: List[str] = field(default_factory=list)
    total_bytes: int = 0
    warnings: List[str] = field(default_factory=list)


def safe_extract_zip(zip_path: Path, dest: Path) -> ExtractReport:
    """ZIP arşivini güvenle çıkarır.

    Korumalar: Zip Slip (yol geçişi) ve sembolik bağlantı reddi, hedef klasör dışına yazmayı
    `resolve()` ile ikinci kez denetleme, üye başına / toplam boyut ve dosya sayısı sınırı,
    aşırı sıkıştırma oranı (zip bombası) tespiti ve atlanan klasörler.

    Args:
        zip_path: Arşiv yolu.
        dest: Hedef klasör (oluşturulur).

    Returns:
        ExtractReport: Rapor.

    Raises:
        ParseError: Arşiv geçersizse veya toplam sınır aşılırsa.
    """
    report = ExtractReport()
    dest.mkdir(parents=True, exist_ok=True)
    dest_root = dest.resolve()
    member_limit = MAX_ARCHIVE_MEMBER_MB * 1024 * 1024
    total_limit = MAX_ARCHIVE_TOTAL_MB * 1024 * 1024
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_FILES * 3:
                raise ParseError(f"Arşivde çok fazla girdi var ({len(infos)}).")
            for info in infos:
                if info.is_dir():
                    continue
                rel = safe_member_path(info.filename)
                if rel is None:
                    report.rejected.append(info.filename)
                    continue
                if should_skip(rel):
                    top = next(p for p in rel.split("/") if p in SKIP_DIRS)
                    report.skipped_dirs[top] = report.skipped_dirs.get(top, 0) + 1
                    continue
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    report.rejected.append(f"{info.filename} (sembolik bağlantı)")
                    continue
                if info.file_size > member_limit:
                    report.too_large.append(f"{rel} ({info.file_size / 1048576:.1f} MB)")
                    continue
                if info.compress_size and info.file_size / max(1, info.compress_size) > 200 and info.file_size > 10 * 1024 * 1024:
                    report.rejected.append(f"{rel} (şüpheli sıkıştırma oranı)")
                    continue
                if len(report.extracted) >= MAX_ARCHIVE_FILES:
                    report.warnings.append(f"Dosya sayısı sınırı ({MAX_ARCHIVE_FILES}) aşıldı; kalanlar atlandı.")
                    break
                target = (dest / rel).resolve()
                if dest_root != target and dest_root not in target.parents:
                    report.rejected.append(info.filename)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(info) as src, target.open("wb") as out:
                    while True:
                        chunk = src.read(COPY_CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > member_limit or report.total_bytes + written > total_limit:
                            break
                        out.write(chunk)
                if written > member_limit:
                    target.unlink(missing_ok=True)
                    report.too_large.append(rel)
                    continue
                report.total_bytes += written
                if report.total_bytes > total_limit:
                    target.unlink(missing_ok=True)
                    raise ParseError(f"Çıkarılan toplam boyut {MAX_ARCHIVE_TOTAL_MB} MB sınırını aştı.")
                report.extracted.append(rel)
    except zipfile.BadZipFile as exc:
        raise ParseError(f"Geçersiz veya bozuk ZIP arşivi: {exc}") from exc
    except ParseError:
        raise
    except (OSError, RuntimeError) as exc:
        raise ParseError(f"Arşiv çıkarılamadı: {exc}") from exc
    if report.skipped_dirs:
        report.warnings.append("Atlanan klasörler: " + ", ".join(f"{k} ({v} dosya)" for k, v in sorted(report.skipped_dirs.items())))
    if report.rejected:
        report.warnings.append(f"{len(report.rejected)} güvenli olmayan girdi reddedildi (yol geçişi/bağlantı).")
    if report.too_large:
        report.warnings.append(f"{len(report.too_large)} dosya {MAX_ARCHIVE_MEMBER_MB} MB üye sınırını aştığı için atlandı.")
    return report


def iter_zip_texts(zip_path: Path, max_total_chars: int = 20_000_000) -> Iterator[Tuple[str, ParsedDocument]]:
    """ZIP üyelerini diske çıkarmadan tek tek ayrıştırır (RAG indeksleme için).

    Args:
        zip_path: Arşiv yolu.
        max_total_chars: Toplam metin sınırı.

    Yields:
        Tuple[str, ParsedDocument]: (göreli yol, ayrıştırılmış belge).
    """
    total = 0
    member_limit = MAX_ARCHIVE_MEMBER_MB * 1024 * 1024
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                rel = safe_member_path(info.filename)
                if info.is_dir() or rel is None or should_skip(rel) or info.file_size > member_limit:
                    continue
                if classify(rel) == "archive":
                    continue
                try:
                    doc = parse_bytes(rel, archive.read(info))
                except ParseError as exc:
                    logger.info("ZIP member skipped (%s): %s", rel, exc)
                    continue
                if not doc.text.strip():
                    continue
                total += len(doc.text)
                if total > max_total_chars:
                    return
                yield rel, doc
    except zipfile.BadZipFile as exc:
        raise ParseError(f"Geçersiz ZIP arşivi: {exc}") from exc


async def stream_upload_to_disk(upload: Any, target: Path, max_bytes: int = MAX_UPLOAD_BYTES) -> int:
    """FastAPI `UploadFile` içeriğini 1 MB'lık parçalarla diske yazar (tamamı belleğe alınmaz).

    Args:
        upload: `fastapi.UploadFile`.
        target: Hedef dosya.
        max_bytes: Boyut sınırı.

    Returns:
        int: Yazılan bayt sayısı.

    Raises:
        ParseError: Sınır aşılırsa (kısmi dosya silinir).
    """
    import asyncio

    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    out = None
    try:
        # Standart kütüphane: dosya işlemleri iş parçacığında yapılır, olay döngüsü bloklanmaz.
        out = await asyncio.to_thread(target.open, "wb")
        while True:
            chunk = await upload.read(COPY_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                raise ParseError(f"Dosya {max_bytes // 1048576} MB yükleme sınırını aşıyor.")
            await asyncio.to_thread(out.write, chunk)
        await asyncio.to_thread(out.close)
        out = None
        return written
    except ParseError:
        if out is not None:
            out.close()
        target.unlink(missing_ok=True)
        raise
    except OSError as exc:
        if out is not None:
            out.close()
        target.unlink(missing_ok=True)
        raise ParseError(f"Dosya diske yazılamadı: {exc}") from exc


OPTIONAL_PACKAGES: Dict[str, str] = {
    "pypdf": "pypdf (PDF)", "docx": "python-docx (DOCX)",
    "openpyxl": "openpyxl (XLSX)", "yaml": "PyYAML (YAML doğrulama)", "PIL": "pillow (görseller)",
    "pytesseract": "pytesseract (OCR)",
}


def missing_optional_packages() -> List[str]:
    """Kurulu olmayan opsiyonel ayrıştırıcı paketlerini döndürür.

    Returns:
        List[str]: Eksik paketlerin açıklamaları.
    """
    import importlib.util

    missing: List[str] = []
    for module, label in OPTIONAL_PACKAGES.items():
        try:
            if importlib.util.find_spec(module) is None:
                missing.append(label)
        except (ImportError, ValueError):
            missing.append(label)
    return missing


def copy_tree_size(path: Path) -> int:
    """Bir klasörün toplam disk boyutunu hesaplar.

    Args:
        path: Klasör.

    Returns:
        int: Bayt.
    """
    total = 0
    try:
        for p in path.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                continue
    except OSError as exc:
        logger.debug("Could not compute size: %s", exc)
    return total


def remove_tree(path: Path) -> None:
    """Klasörü siler (Windows'ta salt okunur dosyalar dahil).

    Args:
        path: Silinecek klasör.
    """
    def _onerror(func: Callable[..., Any], p: str, _exc: Any) -> None:
        """Salt okunur dosyanın iznini açıp silmeyi yeniden dener."""
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError as exc:
            logger.warning("Could not delete: %s (%s)", p, exc)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_onerror)
        else:
            shutil.rmtree(path, onerror=_onerror)
    except FileNotFoundError:
        pass
