# FILE: backend/file_processor.py
"""Çok formatlı dosya işleme ve RAG (Projects kalıcı bilgi tabanı) motoru.

- 60+ metin/kod uzantısı (utf-8, utf-8-sig, cp1254, latin-1 kodlama denemesi)
- PDF (PyMuPDF), DOCX (python-docx), ZIP (2 MB üstü iç dosyalar atlanır)
- Görsellerden Türkçe/İngilizce OCR (pytesseract)
- 10 MB yükleme sınırı, 90.000 token bağlam kırpma
- ChromaDB vektör indeksleme (internet gerektirmeyen yerel hashing gömmeleri)
"""
from __future__ import annotations

import hashlib
import io
import logging
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional

from backend.database import DATA_DIR
from backend.llm_client import count_tokens
from backend.services import file_parser

logger = logging.getLogger("ai_studio.files")

MAX_UPLOAD_BYTES: int = file_parser.MAX_UPLOAD_BYTES  # MAX_UPLOAD_SIZE_MB (varsayılan 100)
MAX_ZIP_MEMBER_BYTES: int = 2 * 1024 * 1024
MAX_CONTEXT_TOKENS: int = 90_000
EMBED_DIM: int = 512
CHUNK_CHARS: int = 1800
CHUNK_OVERLAP: int = 200
ENCODINGS: List[str] = ["utf-8", "utf-8-sig", "cp1254", "latin-1"]

TEXT_EXTENSIONS: set[str] = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".log", ".json", ".jsonl", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".env", ".xml", ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".py", ".pyi", ".ipynb", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".java",
    ".kt", ".kts", ".scala", ".groovy", ".c", ".h", ".cpp", ".cc", ".hpp", ".cs", ".go", ".rs", ".rb",
    ".php", ".pl", ".lua", ".r", ".m", ".swift", ".dart", ".sql", ".sh", ".bash", ".zsh", ".ps1", ".bat",
    ".cmd", ".dockerfile", ".gradle", ".proto", ".graphql", ".gql", ".tex", ".bib", ".svg", ".makefile",
    ".cmake", ".tf", ".hcl", ".ex", ".exs", ".erl", ".hs", ".clj", ".elm", ".nim", ".zig", ".sol", ".vb",
    ".fs", ".asm", ".properties", ".gitignore", ".editorconfig", ".lock",
}
IMAGE_EXTENSIONS: set[str] = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
SPECIAL_TEXT_NAMES: set[str] = {"dockerfile", "makefile", "readme", "license", "procfile", "gemfile"}


class FileProcessingError(Exception):
    """Dosya okunamadığında veya sınır aşıldığında fırlatılır."""


@dataclass
class ExtractResult:
    """Metin çıkarma sonucu."""

    text: str
    kind: str
    warnings: List[str] = field(default_factory=list)


def decode_bytes(data: bytes) -> str:
    """Baytları sırayla utf-8, utf-8-sig, cp1254 ve latin-1 ile çözmeyi dener.

    Args:
        data: Ham bayt içeriği.

    Returns:
        str: Çözülmüş metin.
    """
    for enc in ENCODINGS:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def is_text_name(filename: str) -> bool:
    """Dosya adının metin/kod dosyası olup olmadığını belirler.

    Args:
        filename: Dosya adı.

    Returns:
        bool: Metin dosyasıysa True.
    """
    try:
        path = Path(filename)
        return path.suffix.lower() in TEXT_EXTENSIONS or path.name.lower() in SPECIAL_TEXT_NAMES
    except Exception:
        return False


def extract_pdf_bytes(data: bytes) -> str:
    """PDF içeriğinden metin çıkarır (PyMuPDF).

    Args:
        data: PDF baytları.

    Returns:
        str: Sayfa başlıklı metin.

    Raises:
        FileProcessingError: PyMuPDF yoksa veya PDF bozuksa.
    """
    try:
        import fitz  # type: ignore[import-untyped]  # optional (AGPL), installed only on request
    except ImportError:
        try:
            from pypdf import PdfReader  # type: ignore[import-untyped]
            reader = PdfReader(io.BytesIO(data))
            texts = [(p.extract_text() or "").strip() for p in reader.pages]
            return "\n\n".join(f"--- Sayfa {i} ---\n{t}" for i, t in enumerate(texts, start=1) if t)
        except ImportError as exc:
            raise FileProcessingError("PDF okumak için pypdf kurulu değil (pip install pypdf).") from exc
        except Exception as exc:
            raise FileProcessingError(f"PDF okunamadı: {exc}") from exc
    try:
        pages: List[str] = []
        with fitz.open(stream=data, filetype="pdf") as doc:
            for i, page in enumerate(doc, start=1):
                text = page.get_text("text").strip()
                if text:
                    pages.append(f"--- Sayfa {i} ---\n{text}")
        return "\n\n".join(pages)
    except Exception as exc:
        raise FileProcessingError(f"PDF okunamadı: {exc}") from exc


def extract_docx_bytes(data: bytes) -> str:
    """DOCX içeriğinden paragraf ve tablo metnini çıkarır.

    Args:
        data: DOCX baytları.

    Returns:
        str: Metin.

    Raises:
        FileProcessingError: python-docx yoksa veya dosya bozuksa.
    """
    try:
        import docx  # type: ignore[import-untyped]
    except ImportError as exc:
        raise FileProcessingError("DOCX okumak için python-docx kurulu değil.") from exc
    try:
        document = docx.Document(io.BytesIO(data))
        lines: List[str] = [p.text for p in document.paragraphs if p.text.strip()]
        for t_index, table in enumerate(document.tables, start=1):
            lines.append(f"--- Tablo {t_index} ---")
            for row in table.rows:
                lines.append(" | ".join(cell.text.strip() for cell in row.cells))
        return "\n".join(lines)
    except Exception as exc:
        raise FileProcessingError(f"DOCX okunamadı: {exc}") from exc


def ocr_image_bytes(data: bytes) -> str:
    """Görselden Türkçe+İngilizce OCR uygular; Türkçe dil paketi yoksa İngilizceye düşer.

    Args:
        data: Görsel baytları.

    Returns:
        str: Tanınan metin.

    Raises:
        FileProcessingError: Tesseract/Pillow kullanılamıyorsa.
    """
    try:
        import pytesseract  # type: ignore[import-untyped]
        from PIL import Image
    except ImportError as exc:
        raise FileProcessingError("OCR için pytesseract ve pillow gerekli.") from exc
    try:
        image = Image.open(io.BytesIO(data))
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        try:
            return pytesseract.image_to_string(image, lang="tur+eng").strip()
        except pytesseract.TesseractError:
            return pytesseract.image_to_string(image, lang="eng").strip()
    except pytesseract.TesseractNotFoundError as exc:
        raise FileProcessingError("Tesseract OCR motoru bulunamadı. README'deki kurulum adımlarına bakın.") from exc
    except Exception as exc:
        raise FileProcessingError(f"OCR başarısız: {exc}") from exc


def extract_zip_bytes(data: bytes) -> ExtractResult:
    """ZIP arşivindeki desteklenen dosyaları çıkarır; 2 MB üstü iç dosyaları atlar.

    Args:
        data: ZIP baytları.

    Returns:
        ExtractResult: Birleştirilmiş metin ve uyarılar.

    Raises:
        FileProcessingError: Arşiv bozuksa.
    """
    warnings: List[str] = []
    parts: List[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                if info.is_dir() or "__MACOSX" in info.filename:
                    continue
                if info.file_size > MAX_ZIP_MEMBER_BYTES:
                    warnings.append(f"{info.filename}: 2 MB sınırını aştığı için atlandı")
                    continue
                suffix = Path(info.filename).suffix.lower()
                try:
                    member = archive.read(info)
                    if is_text_name(info.filename):
                        text = decode_bytes(member)
                    elif suffix == ".pdf":
                        text = extract_pdf_bytes(member)
                    elif suffix == ".docx":
                        text = extract_docx_bytes(member)
                    elif suffix in IMAGE_EXTENSIONS:
                        text = ocr_image_bytes(member)
                    else:
                        continue
                except FileProcessingError as exc:
                    warnings.append(f"{info.filename}: {exc}")
                    continue
                if text.strip():
                    parts.append(f"===== {info.filename} =====\n{text.strip()}")
        return ExtractResult("\n\n".join(parts), "zip", warnings)
    except zipfile.BadZipFile as exc:
        raise FileProcessingError(f"Geçersiz ZIP arşivi: {exc}") from exc


def extract_text(filename: str, data: bytes) -> ExtractResult:
    """Bellekteki dosyayı `services.file_parser` ile metne çevirir.

    Args:
        filename: Orijinal dosya adı.
        data: Dosya baytları.

    Returns:
        ExtractResult: Çıkarılmış metin.

    Raises:
        FileProcessingError: Boyut sınırı aşılırsa, dosya ikiliyse veya bozuksa.
    """
    if len(data) > MAX_UPLOAD_BYTES:
        raise FileProcessingError(f"Dosya {file_parser.MAX_UPLOAD_SIZE_MB} MB sınırını aşıyor ({len(data) / 1048576:.1f} MB).")
    try:
        if Path(filename).suffix.lower() == ".zip":
            return extract_zip_bytes(data)
        doc = file_parser.parse_bytes(filename, data)
        if doc.kind == "binary":
            raise FileProcessingError(f"Desteklenmeyen/ikili dosya türü: {Path(filename).suffix or filename}")
        return ExtractResult(doc.text, doc.format, doc.warnings)
    except file_parser.ParseError as exc:
        raise FileProcessingError(str(exc)) from exc
    except FileProcessingError:
        raise
    except Exception as exc:
        raise FileProcessingError(f"Dosya işlenemedi: {exc}") from exc


def extract_text_from_path(path: Path, filename: str, max_total_chars: int = 20_000_000) -> ExtractResult:
    """Diskteki dosyayı belleğe tamamen almadan metne çevirir (ZIP üyeleri tek tek işlenir).

    Args:
        path: Dosya yolu.
        filename: Orijinal ad (uzantı tespiti için).
        max_total_chars: ZIP'ler için toplam metin sınırı.

    Returns:
        ExtractResult: Çıkarılmış metin.

    Raises:
        FileProcessingError: Dosya okunamazsa.
    """
    try:
        if Path(filename).suffix.lower() == ".zip":
            parts: List[str] = []
            count = 0
            for rel, doc in file_parser.iter_zip_texts(path, max_total_chars):
                parts.append(f"===== {rel} =====\n{doc.text.strip()}")
                count += 1
            warnings = [] if parts else ["Arşivde okunabilir dosya bulunamadı."]
            return ExtractResult("\n\n".join(parts), "zip", warnings + [f"{count} dosya indekslendi (node_modules/.venv/.git vb. atlandı)."])
        doc = file_parser.parse_path(path, filename)
        if doc.kind == "binary":
            raise FileProcessingError(f"Desteklenmeyen/ikili dosya türü: {Path(filename).suffix or filename}")
        return ExtractResult(doc.text, doc.format, doc.warnings)
    except file_parser.ParseError as exc:
        raise FileProcessingError(str(exc)) from exc


def truncate_to_tokens(text: str, max_tokens: int = MAX_CONTEXT_TOKENS) -> tuple[str, bool]:
    """Metni token bütçesine sığacak şekilde baştan ve sondan koruyarak kırpar.

    Args:
        text: Kaynak metin.
        max_tokens: Token bütçesi.

    Returns:
        tuple[str, bool]: (kırpılmış metin, kırpıldı mı).
    """
    try:
        if count_tokens(text) <= max_tokens:
            return text, False
        max_chars = int(max_tokens * 3.6)
        head = int(max_chars * 0.7)
        tail = max_chars - head
        marker = f"\n\n[... {len(text) - max_chars} karakter bağlam sınırı nedeniyle çıkarıldı ...]\n\n"
        return text[:head] + marker + text[-tail:], True
    except Exception as exc:
        logger.error("Truncation error: %s", exc)
        return text[: max_tokens * 3], True


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> List[str]:
    """Metni paragraf sınırlarına saygı göstererek örtüşmeli parçalara böler.

    Args:
        text: Kaynak metin.
        size: Parça başına azami karakter.
        overlap: Ardışık parçalar arası örtüşme.

    Returns:
        List[str]: Parçalar.
    """
    try:
        text = text.strip()
        if not text:
            return []
        chunks: List[str] = []
        start = 0
        while start < len(text):
            end = min(len(text), start + size)
            if end < len(text):
                cut = text.rfind("\n\n", start + size // 2, end)
                if cut == -1:
                    cut = text.rfind("\n", start + size // 2, end)
                if cut == -1:
                    cut = text.rfind(" ", start + size // 2, end)
                if cut > start:
                    end = cut
            piece = text[start:end].strip()
            if piece:
                chunks.append(piece)
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
        return chunks
    except Exception as exc:
        logger.error("Chunking error: %s", exc)
        return [text]


_TOKEN_RE = re.compile(r"[\wçğıöşüÇĞİÖŞÜ]+", re.UNICODE)


def embed_texts(texts: List[str]) -> List[List[float]]:
    """Kelime ve karakter üçlüsü özelliklerinden L2-normalize hashing gömmeleri üretir.

    İnternet ve model indirmesi gerektirmez; anlamsal değil sözcüksel benzerlik sağlar.

    Args:
        texts: Gömülecek metinler.

    Returns:
        List[List[float]]: EMBED_DIM boyutlu vektörler.
    """
    vectors: List[List[float]] = []
    for text in texts:
        vec = [0.0] * EMBED_DIM
        try:
            words = _TOKEN_RE.findall(text.lower())
            for word in words:
                h = int(hashlib.md5(word.encode("utf-8")).hexdigest(), 16)
                vec[h % EMBED_DIM] += 1.0 if (h >> 8) & 1 else -1.0
                padded = f"#{word}#"
                for i in range(len(padded) - 2):
                    g = int(hashlib.md5(padded[i:i + 3].encode("utf-8")).hexdigest(), 16)
                    vec[g % EMBED_DIM] += 0.35 if (g >> 8) & 1 else -0.35
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        except Exception as exc:
            logger.debug("Embedding error: %s", exc)
            vectors.append(vec)
    return vectors


class KnowledgeBase:
    """Proje başına ChromaDB koleksiyonu yöneten RAG deposu."""

    def __init__(self, path: Optional[Path] = None) -> None:
        """Kalıcı Chroma istemcisini tembel (lazy) başlatmaya hazırlar.

        Args:
            path: Chroma veri klasörü.
        """
        self.path = path or (DATA_DIR / "chroma")
        self._client: Any = None
        self.available = True
        self.error: Optional[str] = None

    def _get_client(self) -> Any:
        """Chroma istemcisini döndürür (ilk çağrıda oluşturur).

        Returns:
            Any: chromadb.PersistentClient veya None.
        """
        if self._client is not None or not self.available:
            return self._client
        try:
            import chromadb  # type: ignore[import-untyped]
            from chromadb.config import Settings as ChromaSettings  # type: ignore[import-untyped]
            self.path.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(path=str(self.path),
                                                     settings=ChromaSettings(anonymized_telemetry=False))
        except Exception as exc:
            self.available = False
            self.error = f"ChromaDB kullanılamıyor: {exc}"
            logger.error(self.error)
        return self._client

    def _collection(self, project_id: int) -> Any:
        """Projeye ait koleksiyonu getirir/oluşturur.

        Args:
            project_id: Proje kimliği.

        Returns:
            Any: Chroma koleksiyonu veya None.
        """
        client = self._get_client()
        if client is None:
            return None
        try:
            return client.get_or_create_collection(name=f"project_{project_id}", embedding_function=None,
                                                   metadata={"hnsw:space": "cosine"})
        except Exception as exc:
            logger.error("Could not open collection: %s", exc)
            return None

    def add_document(self, project_id: int, file_id: int, filename: str, text: str) -> int:
        """Belgeyi parçalara ayırıp indeksler.

        Args:
            project_id: Proje kimliği.
            file_id: Dosya kaydı kimliği.
            filename: Dosya adı (meta veri).
            text: Belge metni.

        Returns:
            int: İndekslenen parça sayısı.

        Raises:
            FileProcessingError: Chroma kullanılamıyorsa.
        """
        collection = self._collection(project_id)
        if collection is None:
            raise FileProcessingError(self.error or "Vektör veritabanı kullanılamıyor.")
        try:
            chunks = chunk_text(text)
            if not chunks:
                return 0
            batch = 256
            for i in range(0, len(chunks), batch):
                part = chunks[i:i + batch]
                collection.add(
                    ids=[f"{file_id}-{i + j}" for j in range(len(part))],
                    documents=part,
                    embeddings=embed_texts(part),
                    metadatas=[{"file_id": file_id, "filename": filename, "chunk": i + j} for j in range(len(part))],
                )
            return len(chunks)
        except Exception as exc:
            raise FileProcessingError(f"İndeksleme başarısız: {exc}") from exc

    def query(self, project_id: int, query: str, k: int = 6, max_tokens: int = 6000) -> str:
        """Sorguya en yakın parçaları kaynak adlarıyla birlikte döndürür.

        Args:
            project_id: Proje kimliği.
            query: Kullanıcı sorusu.
            k: Getirilecek parça sayısı.
            max_tokens: Bağlam için token üst sınırı.

        Returns:
            str: Biçimlendirilmiş bağlam (boş olabilir).
        """
        collection = self._collection(project_id)
        if collection is None:
            return ""
        try:
            count = collection.count()
            if count == 0:
                return ""
            result = collection.query(query_embeddings=embed_texts([query]), n_results=min(k, count),
                                      include=["documents", "metadatas", "distances"])
            docs = (result.get("documents") or [[]])[0]
            metas = (result.get("metadatas") or [[]])[0]
            out: List[str] = []
            used = 0
            for doc, meta in zip(docs, metas):
                tokens = count_tokens(doc)
                if used + tokens > max_tokens:
                    break
                used += tokens
                out.append(f"[Kaynak: {(meta or {}).get('filename', '?')}]\n{doc}")
            return "\n\n".join(out)
        except Exception as exc:
            logger.error("RAG query failed: %s", exc)
            return ""

    def delete_file(self, project_id: int, file_id: int) -> None:
        """Bir dosyaya ait tüm parçaları siler.

        Args:
            project_id: Proje kimliği.
            file_id: Dosya kaydı kimliği.
        """
        collection = self._collection(project_id)
        if collection is None:
            return
        try:
            collection.delete(where={"file_id": file_id})
        except Exception as exc:
            logger.warning("Could not delete chunks: %s", exc)

    def delete_project(self, project_id: int) -> None:
        """Projenin koleksiyonunu tamamen siler.

        Args:
            project_id: Proje kimliği.
        """
        client = self._get_client()
        if client is None:
            return
        try:
            client.delete_collection(f"project_{project_id}")
        except Exception as exc:
            logger.debug("Could not delete collection (may not exist): %s", exc)


KNOWLEDGE_BASE = KnowledgeBase()
