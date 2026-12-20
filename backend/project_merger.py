# FILE: backend/project_merger.py
"""Proje paketleyici.

`FILE:` bloklarını ayrıştırır, klasör ağacı JSON'ı çıkarır, tek bir birleştirilmiş
`.txt` dosyası ve indirilmeye hazır `.zip` arşivi oluşturur.
"""
from __future__ import annotations

import logging
import re
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("ai_studio.merger")

_FILE_HEADER = re.compile(r"^\s*(?:#|//|<!--|/\*|--)?\s*FILE:\s*([^\s`*>]+)\s*(?:-->|\*/)?\s*$")
SKIP_DIRS: set[str] = {"__pycache__", ".git", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache"}


def safe_relpath(path: str) -> Optional[str]:
    """Yol geçişi (path traversal) içermeyen, normalize edilmiş göreli yol üretir.

    Args:
        path: Ham yol.

    Returns:
        Optional[str]: Güvenli POSIX göreli yol veya geçersizse None.
    """
    try:
        cleaned = path.strip().strip("`'\"").replace("\\", "/")
        cleaned = re.sub(r"^[a-zA-Z]:", "", cleaned).lstrip("/")
        parts = [p for p in PurePosixPath(cleaned).parts if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            return None
        return "/".join(parts)
    except Exception as exc:
        logger.debug("Invalid path '%s': %s", path, exc)
        return None


def parse_file_blocks(text: str) -> List[Tuple[str, str]]:
    """`FILE: yol` başlıklarıyla ayrılmış çok dosyalı metni ayrıştırır.

    Kod çitleri (```) varsa içerikten çıkarılır.

    Args:
        text: Birleşik metin.

    Returns:
        List[Tuple[str, str]]: (göreli yol, içerik) çiftleri.
    """
    blocks: List[Tuple[str, str]] = []
    try:
        current: Optional[str] = None
        buf: List[str] = []

        def _flush() -> None:
            """Biriken bloğu listeye ekler."""
            if current is None:
                return
            lines = list(buf)
            while lines and not lines[0].strip():
                lines.pop(0)
            if lines and lines[0].strip().startswith("```"):
                lines.pop(0)
                while lines and not lines[-1].strip():
                    lines.pop()
                if lines and lines[-1].strip().startswith("```"):
                    lines.pop()
            blocks.append((current, "\n".join(lines).rstrip() + "\n"))

        for line in text.splitlines():
            match = _FILE_HEADER.match(line)
            if match:
                _flush()
                current = safe_relpath(match.group(1))
                buf = []
                continue
            if current is not None:
                buf.append(line)
        _flush()
    except Exception as exc:
        logger.error("Could not parse FILE blocks: %s", exc)
    return [(p, c) for p, c in blocks if p]


def build_tree(paths: List[str], sizes: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """Göreli yollardan iç içe klasör ağacı JSON'ı üretir.

    Args:
        paths: Dosya yolları.
        sizes: Opsiyonel dosya boyutları.

    Returns:
        Dict[str, Any]: `{name, path, type, children}` kökü.
    """
    root: Dict[str, Any] = {"name": "/", "path": "", "type": "dir", "children": []}
    try:
        for path in sorted(paths):
            node = root
            parts = path.split("/")
            for depth, part in enumerate(parts):
                is_file = depth == len(parts) - 1
                sub_path = "/".join(parts[: depth + 1])
                child = next((c for c in node["children"] if c["name"] == part), None)
                if child is None:
                    child = {"name": part, "path": sub_path, "type": "file" if is_file else "dir"}
                    if is_file:
                        child["size"] = (sizes or {}).get(path, 0)
                    else:
                        child["children"] = []
                    node["children"].append(child)
                node = child

        def _sort(n: Dict[str, Any]) -> None:
            """Klasörler önce, sonra alfabetik sıralar."""
            if n.get("children"):
                n["children"].sort(key=lambda c: (c["type"] != "dir", c["name"].lower()))
                for c in n["children"]:
                    _sort(c)

        _sort(root)
    except Exception as exc:
        logger.error("Could not build tree: %s", exc)
    return root


class ProjectMerger:
    """Diskteki proje klasörünü paketler."""

    def __init__(self, project_dir: Path, name: str) -> None:
        """Paketleyiciyi oluşturur.

        Args:
            project_dir: Üretilen dosyaların bulunduğu klasör.
            name: Arşiv kök klasör adı.
        """
        self.project_dir = project_dir
        self.name = re.sub(r"[^\w.-]+", "_", name).strip("_") or "proje"

    def collect(self) -> Dict[str, str]:
        """Klasördeki tüm metin dosyalarını okur.

        Returns:
            Dict[str, str]: göreli_yol -> içerik.
        """
        files: Dict[str, str] = {}
        try:
            if not self.project_dir.exists():
                return files
            for path in sorted(self.project_dir.rglob("*")):
                if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
                    continue
                rel = path.relative_to(self.project_dir).as_posix()
                try:
                    files[rel] = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    files[rel] = path.read_bytes().decode("latin-1")
        except Exception as exc:
            logger.error("Could not collect files: %s", exc)
        return files

    def tree(self) -> Dict[str, Any]:
        """Klasör ağacı JSON'ını döndürür.

        Returns:
            Dict[str, Any]: Ağaç.
        """
        files = self.collect()
        return build_tree(list(files), {p: len(c.encode("utf-8")) for p, c in files.items()})

    def merged_text(self) -> str:
        """Tüm dosyaları `FILE:` başlıklarıyla tek metinde birleştirir.

        Returns:
            str: Birleştirilmiş metin.
        """
        try:
            parts = [f"FILE: {path}\n{content.rstrip()}\n" for path, content in self.collect().items()]
            return "\n".join(parts)
        except Exception as exc:
            logger.error("Merge error: %s", exc)
            return ""

    def write_merged_txt(self, out_path: Path) -> Path:
        """Birleştirilmiş metni dosyaya yazar.

        Args:
            out_path: Hedef .txt yolu.

        Returns:
            Path: Yazılan dosya.
        """
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(self.merged_text(), encoding="utf-8")
            return out_path
        except OSError as exc:
            logger.error("Could not write TXT: %s", exc)
            raise

    def write_zip(self, out_path: Path) -> Path:
        """Proje klasörünü `<ad>/...` köküyle ZIP arşivine yazar.

        Args:
            out_path: Hedef .zip yolu.

        Returns:
            Path: Yazılan arşiv.
        """
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_suffix(".zip.tmp")
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(self.project_dir.rglob("*")):
                    if path.is_file() and not any(part in SKIP_DIRS for part in path.parts):
                        rel = path.relative_to(self.project_dir).as_posix()
                        archive.write(path, f"{self.name}/{rel}")
            tmp.replace(out_path)
            return out_path
        except OSError as exc:
            logger.error("Could not create ZIP: %s", exc)
            raise
