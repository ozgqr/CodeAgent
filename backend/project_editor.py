# FILE: backend/project_editor.py
"""Mevcut proje güncelleme motoru (Agentic mod + yüklenmiş ZIP).

Kullanıcının yüklediği projeyi temel alır ve isteği onun ÜZERİNE uygular:

1. Hazırlık: `workspace/uploads/<id>/files` → `runs/<run>/original` (salt okunur kopya) + `runs/<run>/project`
2. Analiz ve plan: dizin ağacı + önemli dosyalar modele verilir; model ihtiyaç duyduğu ek dosyaları ister
   (en fazla 2 tur), ardından JSON değişiklik planı çıkarır (modify / create / delete).
3. Uygulama: mevcut dosyalar baştan yazılmaz; SEARCH/REPLACE yamaları (girinti toleranslı) uygulanır.
   Büyük dosyalar satır pencereleri halinde işlenir. Tutmayan yamalar hata geri bildirimiyle yeniden istenir;
   Python sözdizimini bozan yama geri alınır; hiç yama tutmazsa küçük dosyalar korumalı biçimde yeniden yazılır.
4. Doğrulama: yalnızca değişiklikle ORTAYA ÇIKAN sözdizimi/import sorunları onarılır (projedeki eski sorunlara
   dokunulmaz). Yüklenen proje güvenlik nedeniyle çalıştırılmaz.
5. Teslim: güncellenmiş projenin ZIP'i + `_degisiklikler/RAPOR.md` + `_degisiklikler/fark.diff`; sohbete özet.
"""
from __future__ import annotations

import difflib
import logging
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.database import utcnow
from backend.llm_client import LLMError, count_tokens
from backend.long_project_engine import LongProjectEngine, RunCancelled, signature_summary, slugify
from backend.project_merger import safe_relpath
from backend.services import upload_store
from backend.services.security_guard import is_sensitive_filename
from backend.validator import (Issue, Repairer, apply_search_replace, check_imports, check_syntax,
                               parse_search_replace, scan_placeholders, strip_code_fences)

logger = logging.getLogger("ai_studio.editor")

MAX_PLAN_ROUNDS: int = 3
MAX_NEED_FILES: int = 12
WINDOW_LINES: int = 260
MAX_PATCH_RETRIES: int = 2
FULL_REWRITE_MAX_LINES: int = 400
MAX_LOAD_BYTES: int = 2 * 1024 * 1024

EDIT_PLAN_SYSTEM: str = (
    "Sen kıdemli bir yazılım mühendisisin. Kullanıcının MEVCUT projesini onun isteğine göre güncelleyeceksin; "
    "yeni bir proje yazmıyorsun. Önce projeyi incele ve bir değişiklik planı çıkar.\n"
    "YALNIZCA şu JSON'u döndür:\n"
    '{"summary": "yapılacakların kısa özeti", "need_files": ["içeriğini görmen gereken dosya yolları"],\n'
    ' "changes": [{"path": "dizin ağacındaki yol", "action": "modify|create|delete",\n'
    '              "description": "bu dosyada tam olarak ne değişecek (fonksiyon/sınıf adlarıyla, ayrıntılı)",\n'
    '              "depends_on": ["ilgili diğer dosyalar"]}],\n'
    ' "run_instructions": "güncellenmiş projenin nasıl çalıştırılacağı (değiştiyse)"}\n'
    "Kurallar:\n"
    "- Planı yapmak için içeriğini görmediğin bir dosyayı değiştirmen gerekiyorsa önce `need_files` ile iste ve "
    "`changes`'i boş bırak (en fazla 12 dosya). İçerikler sana verilince planı tamamla.\n"
    "- Yalnızca istek için GEREKLİ dosyaları değiştir; çalışan kodu gereksiz yere yeniden düzenleme.\n"
    "- Mevcut dosya yollarını dizin ağacında yazdığı gibi AYNEN kullan. Yeni dosyalar için uygun klasörü seç.\n"
    "- Yeni bağımlılık eklersen requirements.txt / package.json gibi dosyaları da `modify` listesine koy."
)

PATCH_SYSTEM: str = (
    "Sen titiz bir yazılım mühendisisin. Mevcut bir dosyada yalnızca istenen değişikliği yaparsın; dokunulmayan kodu "
    "korursun. Değişiklikleri YALNIZCA şu biçimde ver (birden fazla blok olabilir):\n"
    "<<<<<<< SEARCH\n(dosyadaki mevcut satırlar, boşluklarıyla birebir, satır numarası OLMADAN)\n=======\n"
    "(yeni satırlar)\n>>>>>>> REPLACE\n"
    "Kurallar: SEARCH kısmı dosyada tek bir yeri belirleyecek kadar (2-6 satır bağlamla) uzun olsun; yeni kod "
    "eklerken önceki satırları SEARCH'e koyup REPLACE'te o satırlar + yeni kodu yaz. TODO, '...', 'geri kalanı aynı' "
    "gibi placeholder KULLANMA. Bu bölümde değişiklik gerekmiyorsa yalnızca DEĞİŞİKLİK YOK yaz. Açıklama yazma.\n"
    "REPLACE içinde asla <<<<<<<, ======= veya >>>>>>> satırı bulunmasın. Dosya parça parça gösteriliyorsa, "
    "YENİ kod (fonksiyon, sınıf, uç nokta, bileşen, anahtar) yalnızca TEK bir parçaya eklenir: önceki parçalarda "
    "eklendiği bildirilen bir şeyi ASLA tekrar ekleme."
)

_MARKER_RE = re.compile(r"^\s*(<{7}|={7}|>{7})(\s|$)", re.MULTILINE)
_DEF_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\("),                                    # Python fonksiyonu
    re.compile(r"^\s*class\s+(\w+)\b"),                                                     # sınıf
    re.compile(r"^\s*@\w+\.((?:get|post|put|patch|delete|route|api_route)\(\s*[\"'][^\"']+[\"'])"),  # yöntem+yol
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+(\w+)\s*\("),   # JS fonksiyonu
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*[:=]"),                     # JS sabiti
    re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+(\w+)\b"),                    # TS tipi
)


def _definitions(text: str) -> List[Tuple[str, str]]:
    """Metindeki tanım satırlarını (tür, ad) olarak döndürür.

    Args:
        text: Kod.

    Returns:
        List[Tuple[str, str]]: (desen indeksi, ad) çiftleri (yalnızca girintisiz satırlar).
    """
    out: List[Tuple[str, str]] = []
    for line in text.splitlines():
        if line[:1].isspace():
            continue  # yalnızca en üst düzey tanımlar (metotlar / yerel değişkenler aynı adı taşıyabilir)
        for idx, pattern in enumerate(_DEF_PATTERNS):
            match = pattern.match(line)
            if match:
                out.append((str(idx), match.group(1)))
                break
    return out


def duplicate_definitions(content: str, search: str, replace: str) -> List[str]:
    """Bloğun dosyada ZATEN var olan bir tanımı (fonksiyon/sınıf/uç nokta) yeniden ekleyip eklemediğini bulur.

    Pencereli işlemede modelin aynı uç noktayı her pencereye eklemesini engeller.

    Args:
        content: Güncel dosya içeriği.
        search: SEARCH metni.
        replace: REPLACE metni.

    Returns:
        List[str]: Tekrarlanan tanım adları (boşsa sorun yok).
    """
    added = [d for d in _definitions(replace) if d not in _definitions(search)]
    if not added:
        return []
    existing = set(_definitions(content))
    return [name for kind, name in added if (kind, name) in existing]


def structure_issue(rel: str, before: str, after: str) -> Optional[str]:
    """Python dışı dosyalarda yamanın yapıyı bozup bozmadığını ucuz yollarla denetler.

    * JSON: orijinal geçerliyse yeni içerik de geçerli JSON olmalı.
    * JS/TS/JSX/TSX/CSS: orijinalde dengeli olan {}, (), [] sayıları dengesizleşmemeli.
    * Tüm metin dosyaları: yeni çakışma/yama işaretçisi (<<<<<<<, =======, >>>>>>>) eklenmemeli.

    Args:
        rel: Dosya yolu.
        before: Önceki içerik.
        after: Yeni içerik.

    Returns:
        Optional[str]: Sorun açıklaması veya None.
    """
    import json as _json

    if len(_MARKER_RE.findall(after)) > len(_MARKER_RE.findall(before)):
        return "yama işaretçisi (<<<<<<< / ======= / >>>>>>>) dosyaya karıştı"
    lower = rel.lower()
    if lower.endswith(".json"):
        try:
            _json.loads(before)
        except ValueError:
            return None
        try:
            _json.loads(after)
        except ValueError as exc:
            return f"JSON bozuldu: {exc}"
        return None
    if lower.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".css", ".scss", ".vue")):
        for open_ch, close_ch in (("{", "}"), ("(", ")"), ("[", "]")):
            if before.count(open_ch) == before.count(close_ch) and after.count(open_ch) != after.count(close_ch):
                return (f"'{open_ch}{close_ch}' parantezleri dengesiz kaldı "
                        f"({after.count(open_ch)} açılış / {after.count(close_ch)} kapanış)")
    return None


def read_text(path: Path) -> Optional[str]:
    """Dosyayı metin olarak okur; ikiliyse None döner.

    Args:
        path: Dosya yolu.

    Returns:
        Optional[str]: İçerik veya None.
    """
    try:
        data = path.read_bytes()
        if b"\x00" in data[:8192]:
            return None
        for enc in ("utf-8", "utf-8-sig", "cp1254", "latin-1"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", "replace")
    except OSError as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None


def unified_diff(rel: str, before: Optional[str], after: Optional[str]) -> str:
    """İki içerik arasında birleşik fark (unified diff) üretir.

    Args:
        rel: Dosya yolu.
        before: Eski içerik (yeni dosyada None).
        after: Yeni içerik (silinen dosyada None).

    Returns:
        str: Diff metni (değişiklik yoksa boş).
    """
    try:
        a = (before or "").splitlines(keepends=True)
        b = (after or "").splitlines(keepends=True)
        if a and not a[-1].endswith("\n"):
            a[-1] += "\n"
        if b and not b[-1].endswith("\n"):
            b[-1] += "\n"
        return "".join(difflib.unified_diff(a, b, fromfile="/dev/null" if before is None else f"a/{rel}",
                                            tofile="/dev/null" if after is None else f"b/{rel}", n=3))
    except Exception as exc:
        logger.error("Could not produce diff (%s): %s", rel, exc)
        return ""


def diff_stats(diff: str) -> Tuple[int, int]:
    """Diff içindeki eklenen/silinen satır sayılarını döndürür.

    Args:
        diff: Unified diff.

    Returns:
        Tuple[int, int]: (eklenen, silinen).
    """
    added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
    return added, removed


def run_change_status(run_dir: Path) -> Dict[str, str]:
    """Çalıştırmadaki dosyaların orijinale göre durumunu hesaplar.

    Args:
        run_dir: `runs/<id>` klasörü.

    Returns:
        Dict[str, str]: yol → `modified | created | deleted | unchanged`.
    """
    original, project = run_dir / "original", run_dir / "project"
    status: Dict[str, str] = {}
    try:
        orig = {p.relative_to(original).as_posix(): p for p in original.rglob("*") if p.is_file()} if original.exists() else {}
        new = {p.relative_to(project).as_posix(): p for p in project.rglob("*") if p.is_file() and "__pycache__" not in p.parts} if project.exists() else {}
        for rel in set(orig) | set(new):
            if rel not in new:
                status[rel] = "deleted"
            elif rel not in orig:
                status[rel] = "created"
            else:
                a, b = orig[rel], new[rel]
                same = a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()
                status[rel] = "unchanged" if same else "modified"
    except OSError as exc:
        logger.error("Could not compute status: %s", exc)
    return status


def run_diff(run_dir: Path, rel: Optional[str] = None) -> str:
    """Bir dosyanın veya tüm değişikliklerin diff'ini döndürür.

    Args:
        run_dir: `runs/<id>` klasörü.
        rel: Dosya yolu (None ise tümü).

    Returns:
        str: Unified diff.
    """
    statuses = run_change_status(run_dir)
    paths = [rel] if rel else sorted(p for p, s in statuses.items() if s != "unchanged")
    out: List[str] = []
    for path in paths:
        state = statuses.get(path, "unchanged")
        before = read_text(run_dir / "original" / path) if state in ("modified", "deleted") else None
        after = read_text(run_dir / "project" / path) if state in ("modified", "created") else None
        if state == "unchanged":
            continue
        if state != "created" and before is None and (run_dir / "original" / path).exists():
            out.append(f"Binary files a/{path} and b/{path} differ\n")
            continue
        out.append(unified_diff(path, before, after))
    return "".join(out)



_PLAN_LIST_KEYS: Tuple[str, ...] = ("changes", "files", "edits", "modifications", "file_changes", "tasks",
                                    "degisiklikler", "değişiklikler", "dosyalar", "operations")
_NEED_KEYS: Tuple[str, ...] = ("need_files", "needed_files", "files_to_read", "read_files", "request_files", "need")
_ACTION_MAP: Dict[str, str] = {
    "modify": "modify", "update": "modify", "edit": "modify", "change": "modify", "patch": "modify", "replace": "modify",
    "değiştir": "modify", "degistir": "modify", "güncelle": "modify", "guncelle": "modify", "düzenle": "modify",
    "create": "create", "add": "create", "new": "create", "oluştur": "create", "olustur": "create", "ekle": "create",
    "yeni": "create", "delete": "delete", "remove": "delete", "sil": "delete", "kaldır": "delete", "kaldir": "delete",
}


def _tr_lower(text: str) -> str:
    """Türkçe büyük harfleri doğru küçültür (İ→i, I→ı).

    Args:
        text: Metin.

    Returns:
        str: Küçük harfli metin.
    """
    return text.replace("İ", "i").replace("I", "ı").lower() if any(c in text for c in "ÇĞİÖŞÜ") else text.lower()


def _snippet(text: str, limit: int = 200) -> str:
    """Model cevabından tek satırlık kısa alıntı üretir.

    Args:
        text: Metin.
        limit: Karakter sınırı.

    Returns:
        str: Alıntı.
    """
    flat = re.sub(r"\s+", " ", text or "").strip()
    return (flat[:limit] + "…") if len(flat) > limit else (flat or "(boş cevap)")


def _json_candidates(text: str) -> List[Any]:
    """Metindeki tüm JSON nesnelerini (kod çitleri ve düz metin) sırayla döndürür.

    Args:
        text: Model cevabı.

    Returns:
        List[Any]: Ayrıştırılabilen değerler.
    """
    import json as _json

    found: List[Any] = []
    for block in re.findall(r"```[\w-]*\s*\n(.*?)```", text or "", re.S):
        try:
            found.append(_json.loads(block.strip()))
        except ValueError:
            continue
    decoder = _json.JSONDecoder()
    tries = 0
    i = 0
    stripped = (text or "").strip()
    if stripped.startswith("["):
        try:
            found.append(_json.loads(stripped))
        except ValueError:
            pass
    while i < len(text or "") and tries < 400:
        if text[i] in "{[":
            tries += 1
            try:
                value, end = decoder.raw_decode(text[i:])
                found.append(value)
                i += max(1, end)
                continue
            except ValueError:
                pass
        i += 1
    return found


def _unwrap(value: Any) -> Any:
    """`{"plan": {...}}` gibi sarmalanmış planları açar.

    Args:
        value: JSON değeri.

    Returns:
        Any: İç değer.
    """
    if isinstance(value, dict):
        for key in ("plan", "result", "response", "output"):
            if isinstance(value.get(key), dict):
                return value[key]
    return value


def extract_changes(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Farklı anahtar adlarıyla yazılmış değişiklik listesini standart biçime çevirir.

    Args:
        raw: Plan nesnesi.

    Returns:
        List[Dict[str, Any]]: `{path, action, description, depends_on}` listesi.
    """
    raw = _unwrap(raw)
    items: List[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        for key in _PLAN_LIST_KEYS:
            if isinstance(raw.get(key), list) and raw[key]:
                items = raw[key]
                break
    out: List[Dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            parsed = parse_line_plan(item)
            out.extend(parsed)
            continue
        if not isinstance(item, dict):
            continue
        path = next((str(item[k]) for k in ("path", "file", "filename", "file_path", "filepath", "dosya", "target")
                     if item.get(k)), "")
        if not path:
            continue
        action_raw = _tr_lower(str(next((item[k] for k in ("action", "type", "operation", "op", "change_type", "islem", "işlem")
                                         if item.get(k)), "modify"))).strip()
        action = _ACTION_MAP.get(action_raw, _ACTION_MAP.get(action_raw.split()[0] if action_raw else "", "modify"))
        desc = next((str(item[k]) for k in ("description", "details", "change", "changes", "what", "summary",
                                            "aciklama", "açıklama", "reason", "instructions") if item.get(k)), "")
        deps = item.get("depends_on") or item.get("related") or []
        out.append({"path": path, "action": action, "description": desc,
                    "depends_on": [str(d) for d in deps] if isinstance(deps, list) else []})
    return out


def plan_need_files(raw: Dict[str, Any]) -> List[str]:
    """Planın istediği ek dosyaları döndürür.

    Args:
        raw: Plan nesnesi.

    Returns:
        List[str]: Yollar.
    """
    raw = _unwrap(raw)
    if not isinstance(raw, dict):
        return []
    for key in _NEED_KEYS:
        value = raw.get(key)
        if isinstance(value, list):
            return [str(v) for v in value if v]
    return []


def find_plan_json(text: str) -> Optional[Dict[str, Any]]:
    """Cevaptaki JSON adayları arasından değişiklik planını seçer.

    Önce en çok değişiklik içeren aday, yoksa ek dosya isteyen aday, yoksa plan anahtarı taşıyan aday seçilir.
    (Cevapta alıntılanmış `package.json` gibi başka JSON'lar plan sanılmaz.)

    Args:
        text: Model cevabı.

    Returns:
        Optional[Dict[str, Any]]: Plan veya None.
    """
    best: Optional[Dict[str, Any]] = None
    best_score = -1
    for cand in _json_candidates(text):
        value = _unwrap(cand)
        if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            value = {"changes": value}
        if not isinstance(value, dict):
            continue
        n_changes = len(extract_changes(value))
        has_need = bool(plan_need_files(value))
        has_keys = any(k in value for k in (*_PLAN_LIST_KEYS, *_NEED_KEYS, "summary"))
        score = n_changes * 10 + (5 if has_need else 0) + (1 if has_keys else 0)
        if has_keys and score > best_score:
            best, best_score = value, score
    return best


def parse_line_plan(text: str) -> List[Dict[str, Any]]:
    """`MODIFY | yol | açıklama` biçimindeki satırları değişikliklere çevirir.

    Args:
        text: Model cevabı.

    Returns:
        List[Dict[str, Any]]: Değişiklikler.
    """
    out: List[Dict[str, Any]] = []
    pattern = re.compile(r"^\s*(?:[-*\d.)]+\s*)?\**\s*([A-Za-zÇĞİÖŞÜçğıöşü]+)\**\s*[|:]\s*`?([^\s|`]+)`?\s*(?:[|:\-–]\s*(.*))?$")
    for line in (text or "").splitlines():
        m = pattern.match(line)
        if not m:
            continue
        action = _ACTION_MAP.get(_tr_lower(m.group(1)))
        if action is None or "/" not in m.group(2) and "." not in m.group(2):
            continue
        out.append({"path": m.group(2), "action": action, "description": (m.group(3) or "").strip(), "depends_on": []})
    return out


class ProjectEditEngine(LongProjectEngine):
    """Yüklenmiş bir projeyi kullanıcının isteğine göre güncelleyen motor."""

    def __init__(self, *args: Any, base_upload_id: str, **kwargs: Any) -> None:
        """Motoru yapılandırır.

        Args:
            *args: `LongProjectEngine` argümanları.
            base_upload_id: Temel alınacak yükleme.
            **kwargs: `LongProjectEngine` anahtar argümanları.
        """
        super().__init__(*args, **kwargs)
        self.base_upload_id = base_upload_id
        self.original_dir = self.run_dir / "original"
        self.originals: Dict[str, str] = {}
        self.changes: List[Dict[str, Any]] = []
        self.applied: Dict[str, str] = {}
        self.change_summary = ""
        self.tree_text = ""
        self.eol: Dict[str, str] = {}
        self.upload_root = ""
        self.all_paths: Set[str] = set()

    def write_file(self, rel_path: str, content: str) -> None:
        """Dosyayı orijinal satır sonu biçimini (CRLF/LF) koruyarak yazar.

        Args:
            rel_path: Göreli yol.
            content: İçerik ("\n" satır sonlu).
        """
        content = content.replace("\r\n", "\n")
        target = self.project_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.replace("\n", self.eol.get(rel_path, "\n"))
        # newline="" → Windows'ta "\n" otomatik "\r\n"ye çevrilmez (çift CR oluşmaz).
        with open(target, "w", encoding="utf-8", newline="") as handle:
            handle.write(data)
        self.files[rel_path] = content

    # -- akış --------------------------------------------------------------------

    async def run(self) -> str:
        """Güncelleme çalıştırmasını yürütür.

        Returns:
            str: completed | failed | cancelled
        """
        status = "failed"
        error: Optional[str] = None
        try:
            await self.set_phase("planning", 1)
            await self.prepare()
            await self.plan_changes()
            await self.set_phase("generating", 15)
            await self.apply_changes()
            await self.set_phase("validating", 85)
            await self.validate_changes()
            if not self.applied:
                raise LLMError("Hiçbir değişiklik uygulanamadı.")
            status = "completed"
        except RunCancelled:
            status, error = "cancelled", "Kullanıcı tarafından iptal edildi."
            await self.emit("warning", "Çalıştırma iptal edildi. O ana kadar uygulanan değişiklikler indirilebilir.", None, {})
        except LLMError as exc:
            error = f"LLM hatası: {exc}"
            await self.emit("error", error, None, {})
        except Exception as exc:
            logger.exception("Edit run failed")
            error = f"{type(exc).__name__}: {exc}"
            await self.emit("error", f"Kritik hata: {error}", None, {})
        zip_path = await self.package(status)
        await self.notify(status, error, zip_path)
        self.result_status, self.result_error = status, error
        await self.update(status=status, error=error, finished_at=utcnow(),
                          progress=100 if status == "completed" else None)
        await self.emit("done", f"Çalıştırma sona erdi: {status}", None, {"status": status})
        return status

    async def prepare(self) -> None:
        """Yüklemeyi çalıştırma klasörüne kopyalar ve metin dosyalarını belleğe alır.

        Raises:
            LLMError: Yükleme bulunamazsa.
        """
        try:
            meta = upload_store.load_meta(self.base_upload_id)
            source = upload_store.upload_dir(self.base_upload_id) / "files"
        except upload_store.UploadError as exc:
            raise LLMError(f"Temel proje bulunamadı: {exc}") from exc
        # Önceki güncellemelerin raporları (_degisiklikler/) projenin parçası değildir.
        all_files = [f for f in meta.get("files", []) if "_degisiklikler" not in f["path"].split("/")]
        # ZIP tek bir kök klasör içeriyorsa (ör. ai-studio/...), o klasör proje kökü kabul edilir; böylece çıktı
        # ZIP'i aynı kök adıyla üretilir ve her güncellemede iç içe "-guncel" klasörleri oluşmaz.
        root = ""
        while True:
            rest = [f["path"][len(root) + 1:] if root else f["path"] for f in all_files]
            tops = {p.split("/", 1)[0] for p in rest}
            if len(tops) != 1 or not all("/" in p for p in rest):
                break
            top = next(iter(tops))
            # İlk kök her zaman açılır; daha derin tek klasörler yalnızca eski sürümlerin ürettiği iç içe
            # "...-guncel" klasörleriyse açılır (ör. a-guncel/b-guncel/proje/...).
            if root and not top.endswith("-guncel") and not root.split("/")[-1].endswith("-guncel"):
                break
            root = f"{root}/{top}" if root else top
        if root:
            source = source / root
        ignore = shutil.ignore_patterns("_degisiklikler")
        for target in (self.original_dir, self.project_dir):
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(source, target, ignore=ignore)
        self.upload_root = root
        rel_files: List[Dict[str, Any]] = []
        parsed_dir = upload_store.upload_dir(self.base_upload_id) / ".parsed"
        for f in all_files:
            rel = f["path"][len(root) + 1:] if root else f["path"]
            rel_files.append({**f, "path": rel})
            path = self.project_dir / rel
            if f.get("readable") and path.is_file() and path.stat().st_size <= MAX_LOAD_BYTES \
                    and not (parsed_dir / (f["path"] + ".txt")).exists():
                text = read_text(path)
                if text is not None and upload_store.REDACT_SECRETS and is_sensitive_filename(rel):
                    text = None  # .env, *.pem vb. içerik modele gösterilmez (bağlamda yer tutucu görünür)
                if text is not None:
                    if "\r\n" in text:
                        self.eol[rel] = "\r\n"
                        text = text.replace("\r\n", "\n")
                    self.files[rel] = text
                    self.originals[rel] = text
        self.all_paths = {f["path"] for f in rel_files}
        self.tree_text, hidden = upload_store.render_tree(rel_files, 400)
        if hidden:
            self.tree_text += f"\n… ve {hidden} dosya daha"
        base = root.split("/")[-1] if root else PurePosixPath(meta.get("name", "proje")).stem
        # "proje-guncel-guncel" zincirini önle
        base = re.sub(r"(-guncel)+$", "", slugify(base)) or "proje"
        self.zip_top = (root.split("/")[-1] if root else "") or base
        self.name = slugify(f"{base}-guncel")
        await self.update(name=self.name)
        await self.emit("info", f"Temel proje hazır: {meta.get('name')} · {meta.get('file_count', 0)} dosya "
                                f"({len(self.files)} metin dosyası analiz için yüklendi).", None,
                        {"upload_id": self.base_upload_id})

    # -- plan ----------------------------------------------------------------------

    def _context_chars(self) -> int:
        """Analiz için karakter bütçesi.

        Returns:
            int: Karakter sayısı.
        """
        return max(24000, int(self.budget * 3.6 * 0.6))

    def _file_block(self, rel: str, cap: int) -> str:
        """Bir dosyanın içeriğini (gerekirse baş kısmı + imza özeti) blok olarak döndürür.

        Args:
            rel: Yol.
            cap: Karakter sınırı.

        Returns:
            str: Markdown blok.
        """
        text = self.files.get(rel)
        if text is None:
            try:
                upload_rel = f"{self.upload_root}/{rel}" if self.upload_root else rel
                head, total, truncated = upload_store.read_text_head(self.base_upload_id, upload_rel, cap)
                return f"#### {rel} — {total} satır{' (kırpıldı)' if truncated else ''}\n```\n{head}\n```"
            except upload_store.UploadError as exc:
                return f"#### {rel}\n({exc})"
        if len(text) <= cap:
            return f"#### {rel} — {text.count(chr(10)) + 1} satır\n```\n{text}\n```"
        summary = signature_summary(rel, text, 80)
        head = text[: max(0, cap - len(summary) - 200)]
        return (f"#### {rel} — {text.count(chr(10)) + 1} satır (ilk kısmı + imza özeti)\n```\n{head}\n```\n"
                f"İmza özeti:\n```\n{summary}\n```")

    def _resolve(self, raw: str) -> Optional[str]:
        """Model yolunu projedeki gerçek yola çözer (ortak kök klasör toleransı).

        Args:
            raw: Modelin verdiği yol.

        Returns:
            Optional[str]: Gerçek yol (yoksa güvenli ham yol) veya geçersizse None.
        """
        rel = safe_relpath(raw or "")
        if rel is None:
            return None
        if self.upload_root and rel.startswith(self.upload_root + "/") and rel not in self.all_paths:
            rel = rel[len(self.upload_root) + 1:]
        if rel in self.all_paths or rel in self.files:
            return rel
        lowered = {p.lower(): p for p in self.all_paths}
        if rel.lower() in lowered:
            return lowered[rel.lower()]
        # Model ortak bir üst klasörü atlamış veya fazladan eklemiş olabilir: sonu eşleşen tek dosya
        candidates = [p for p in self.all_paths if p.endswith("/" + rel) or rel.endswith("/" + p)]
        return candidates[0] if len(candidates) == 1 else rel

    async def plan_changes(self) -> None:
        """Projeyi analiz edip değişiklik planını çıkarır (ek dosya isteme turları + satır biçimli yedek).

        Raises:
            LLMError: Geçerli plan üretilemezse (modelin son cevabı mesajda gösterilir).
        """
        budget = self._context_chars()
        base_ctx, _ = upload_store.build_attachment_context([self.base_upload_id], self.prompt, budget)
        if self.upload_root:
            # Bağlamdaki yollar proje köküne göre olsun (ZIP'in kök klasörü atılır).
            base_ctx = re.sub(rf"(?m)(^#### |`){re.escape(self.upload_root)}/", r"\1", base_ctx)
            base_ctx = base_ctx.replace(f"{self.upload_root}/", "")
        extra: List[str] = []
        shown: Set[str] = set(re.findall(r"^#### (\S+)", base_ctx, re.M))
        last_error = ""
        last_text = ""
        changes: List[Dict[str, Any]] = []
        raw: Dict[str, Any] = {}
        for round_no in range(1, MAX_PLAN_ROUNDS + 1):
            user = (f"KULLANICININ İSTEĞİ:\n{self.prompt}\n\nPROJE:\n{base_ctx}"
                    + (("\n\nİSTEDİĞİN EK DOSYALAR:\n" + "\n\n".join(extra)) if extra else "")
                    + (f"\n\nÖnceki yanıtın kullanılamadı: {last_error}. Yalnızca istenen JSON'u ver; "
                       "`changes` listesi en az bir öğe içermeli." if last_error else "")
                    + ("\n\nArtık ek dosya isteyemezsin; `changes` listesini şimdi doldur." if round_no == MAX_PLAN_ROUNDS else ""))
            text, finish = await self.llm_call(EDIT_PLAN_SYSTEM, user, max_tokens=12000, temperature=0.2)
            last_text = text
            self._debug_log(f"PLAN TUR {round_no} (bitiş: {finish})", text)
            found = find_plan_json(text)
            if found is None:
                last_error = "cevapta geçerli bir JSON planı bulunamadı" + (" (cevap kesildi)" if finish == "length" else "")
                await self.emit("warning", f"Plan ayrıştırılamadı (tur {round_no}): {last_error}. Model cevabı: "
                                           f"{_snippet(text)}", None, {})
                continue
            raw = found
            requested = [r for r in (self._resolve(str(p)) for p in plan_need_files(raw)) if r]
            need = [r for r in requested if r not in shown]
            already = [r for r in requested if r in shown]
            changes = extract_changes(raw)
            if already and not need and not changes:
                extra.append(f"(Not: İstediğin {', '.join(already[:8])} dosyalarının içeriği zaten yukarıda verildi. "
                             "Ek dosya isteme; değişiklik planını şimdi tamamla.)")
            if need and round_no < MAX_PLAN_ROUNDS:
                need = need[:MAX_NEED_FILES]
                await self.emit("info", f"Model {len(need)} dosyayı inceliyor: {', '.join(need)}", None, {"files": need})
                per = max(3000, budget // max(1, len(need)))
                for rel in need:
                    extra.append(self._file_block(rel, min(per, 16000)))
                    shown.add(rel)
                if not changes:
                    continue
            if changes:
                break
            last_error = "`changes` listesi boştu"
            await self.emit("warning", f"Plan boş geldi (tur {round_no}). Model cevabı: {_snippet(text)}", None, {})
        if not changes:
            changes, last_text = await self._line_plan_fallback(base_ctx, extra)
        if not changes:
            raise LLMError("Model bir değişiklik planı çıkaramadı. İsteği daha somut yazmayı deneyin (hangi özellik/dosya "
                           f"değişmeli). Modelin son cevabı: {_snippet(last_text, 300)}")
        self.changes = self._normalize_changes(changes)
        if not self.changes:
            raise LLMError("Plandaki dosya yollarının hiçbiri projede bulunamadı. Plan: "
                           + ", ".join(str(c.get("path")) for c in changes[:10]))
        self.change_summary = str(raw.get("summary") or raw.get("ozet") or raw.get("özet") or "")
        self.plan = {
            "name": self.name, "zip_top": self.zip_top, "mode": "edit", "summary": self.change_summary, "language": "",
            "entry_point": "", "run_instructions": str(raw.get("run_instructions") or ""),
            "files": [{"path": c["path"], "purpose": c["description"], "estimated_lines": 120,
                       "depends_on": c["depends_on"], "public_api": [], "action": c["action"]} for c in self.changes],
        }
        await self.update(plan=self.plan, total_files=len(self.changes))
        counts = {a: sum(1 for c in self.changes if c["action"] == a) for a in ("modify", "create", "delete")}
        await self.emit("plan", f"Değişiklik planı: {counts['modify']} dosya değişecek, {counts['create']} yeni, "
                                f"{counts['delete']} silinecek. {self.change_summary[:200]}", None, {"plan": self.plan})

    async def _line_plan_fallback(self, base_ctx: str, extra: List[str]) -> Tuple[List[Dict[str, Any]], str]:
        """JSON üretemeyen modeller için satır biçimli basit plan ister.

        Args:
            base_ctx: Proje bağlamı.
            extra: İstenmiş ek dosyalar.

        Returns:
            Tuple[List[Dict[str, Any]], str]: (değişiklikler — boş olabilir, modelin ham cevabı).
        """
        await self.emit("info", "JSON planı alınamadı; basit satır biçimiyle yeniden isteniyor.", None, {})
        system = ("Sen kıdemli bir yazılım mühendisisin. Kullanıcının isteğini mevcut projeye uygulamak için hangi "
                  "dosyaların değişmesi gerektiğini listele. YALNIZCA şu biçimde, her satıra bir dosya yaz:\n"
                  "MODIFY | dosya/yolu.py | bu dosyada ne değişecek\nCREATE | yeni/dosya.py | ne içerecek\n"
                  "DELETE | dosya/yolu.py | neden silinecek\nBaşka hiçbir şey yazma. En az bir satır olmalı.")
        user = (f"KULLANICININ İSTEĞİ:\n{self.prompt}\n\nPROJE:\n{base_ctx}"
                + (("\n\nEK DOSYALAR:\n" + "\n\n".join(extra)) if extra else ""))
        text, finish = await self.llm_call(system, user, max_tokens=4000, temperature=0.2)
        self._debug_log(f"SATIR PLANI (bitiş: {finish})", text)
        changes = parse_line_plan(text)
        if not changes:
            await self.emit("warning", f"Satır biçimli plan da alınamadı. Model cevabı: {_snippet(text)}", None, {})
        return changes, text

    def _debug_log(self, title: str, text: str) -> None:
        """Modelin ham plan cevabını teşhis için `runs/<id>/plan_debug.txt` dosyasına ekler.

        Args:
            title: Başlık.
            text: Ham cevap.
        """
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            with (self.run_dir / "plan_debug.txt").open("a", encoding="utf-8") as fh:
                fh.write(f"\n===== {title} =====\n{text}\n")
        except OSError as exc:
            logger.debug("Could not write diagnostic log: %s", exc)

    def _normalize_changes(self, items: List[Any]) -> List[Dict[str, Any]]:
        """Plan değişikliklerini doğrular, yolları çözer, eylemleri düzeltir.

        Args:
            items: Ham değişiklik listesi.

        Returns:
            List[Dict[str, Any]]: Normalize değişiklikler.
        """
        out: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for item in items[:80]:
            if not isinstance(item, dict):
                continue
            rel = self._resolve(str(item.get("path") or ""))
            if not rel or rel in seen:
                continue
            action = str(item.get("action") or "modify").lower()
            exists = (self.project_dir / rel).is_file()
            if action not in ("modify", "create", "delete"):
                action = "modify"
            if action == "create" and exists:
                action = "modify"
            if action in ("modify", "delete") and not exists:
                if action == "delete":
                    continue
                action = "create"
            if action == "modify" and rel not in self.files:
                # İkili veya çok büyük dosya: yama uygulanamaz.
                continue
            seen.add(rel)
            deps = [d for d in (self._resolve(str(x)) for x in (item.get("depends_on") or [])) if d]
            out.append({"path": rel, "action": action, "description": str(item.get("description") or "").strip(),
                        "depends_on": deps})
        # Önce yeni dosyalar (değiştirilen dosyalar onlara başvurabilir), en son silmeler.
        order = {"create": 0, "modify": 1, "delete": 2}
        return sorted(out, key=lambda c: order[c["action"]])

    # -- uygulama ------------------------------------------------------------------

    def _plan_overview(self) -> str:
        """Yeni dosya üretimi için proje bağlamı (ağaç + değişiklik listesi).

        Returns:
            str: Özet.
        """
        changes = "\n".join(f"- [{c['action']}] {c['path']}: {c['description'][:200]}" for c in self.changes)
        tree = self.tree_text if len(self.tree_text) < 8000 else self.tree_text[:8000] + "\n…"
        return (f"MEVCUT PROJE güncelleniyor. Özet: {self.change_summary}\nDizin ağacı:\n{tree}\n\n"
                f"Planlanan değişiklikler:\n{changes}")

    def _related_context(self, change: Dict[str, Any], budget_chars: int) -> str:
        """Bir değişiklik için ilgili dosyaların imza özetlerini toplar.

        Args:
            change: Değişiklik.
            budget_chars: Karakter bütçesi.

        Returns:
            str: Bağlam.
        """
        parts: List[str] = []
        used = 0
        for rel in change.get("depends_on", []):
            if rel in self.files and rel != change["path"]:
                block = f"### {rel} (imza özeti)\n{signature_summary(rel, self.files[rel], 40)}"
                if used + len(block) > budget_chars:
                    break
                parts.append(block)
                used += len(block)
        return "\n\n".join(parts)

    async def apply_changes(self) -> None:
        """Plandaki değişiklikleri sırayla uygular."""
        total = len(self.changes)
        for index, change in enumerate(self.changes):
            await self.checkpoint()
            rel, action = change["path"], change["action"]
            await self.emit("file", f"{ {'modify': 'Güncelleniyor', 'create': 'Oluşturuluyor', 'delete': 'Siliniyor'}[action]} "
                                    f"({index + 1}/{total}): {rel}", rel, {"state": "generating", "action": action})
            try:
                if action == "delete":
                    (self.project_dir / rel).unlink(missing_ok=True)
                    self.files.pop(rel, None)
                    self.applied[rel] = "deleted"
                elif action == "create":
                    spec = {"path": rel, "purpose": change["description"] + "\n(Mevcut projeye eklenen yeni dosya.)",
                            "estimated_lines": 120, "depends_on": change["depends_on"], "public_api": []}
                    self.write_file(rel, await self.produce_file(spec))
                    self.applied[rel] = "created"
                else:
                    if await self.modify_file(change):
                        self.applied[rel] = "modified"
            except (LLMError, RunCancelled):
                raise
            except Exception as exc:
                logger.exception("Could not apply change: %s", rel)
                await self.emit("warning", f"{rel}: değişiklik uygulanamadı ({type(exc).__name__}: {exc}).", rel, {})
            diff = unified_diff(rel, self.originals.get(rel) if action != "create" else None,
                                None if action == "delete" else self.files.get(rel))
            added, removed = diff_stats(diff)
            if rel in self.applied:
                label = {"modified": "Güncellendi", "created": "Oluşturuldu", "deleted": "Silindi"}[self.applied[rel]]
                await self.emit("file", f"{label}: {rel} (+{added} / -{removed})", rel,
                                {"state": "done", "action": action, "added": added, "removed": removed})
            await self.update(done_files=index + 1, progress=15 + 70 * (index + 1) / max(1, total))

    def _windows(self, content: str) -> List[Tuple[int, int]]:
        """Dosyayı model penceresine sığacak satır aralıklarına böler.

        Args:
            content: İçerik.

        Returns:
            List[Tuple[int, int]]: 1 tabanlı (başlangıç, bitiş) aralıkları.
        """
        lines = content.splitlines()
        if count_tokens(content) <= max(3000, int(self.budget * 0.45)):
            return [(1, max(1, len(lines)))]
        return [(s, min(len(lines), s + WINDOW_LINES - 1)) for s in range(1, len(lines) + 1, WINDOW_LINES)]

    @staticmethod
    def _relevant_windows(content: str, windows: List[Tuple[int, int]], description: str) -> List[Tuple[int, int]]:
        """Büyük dosyada yalnızca değişiklikle ilgili pencereleri seçer (LLM çağrısı/kota tasarrufu).

        Açıklamada geçen tanımlayıcılar (ör. `fonksiyon_adi`, `ClassName`, `"metin"`) dosyada aranır; bunları içeren
        pencereler ve importların bulunduğu ilk pencere seçilir. Eşleşme yoksa tüm pencereler döner.

        Args:
            content: Dosya içeriği.
            windows: Tüm pencereler.
            description: Değişiklik açıklaması.

        Returns:
            List[Tuple[int, int]]: Seçilen pencereler.
        """
        if len(windows) <= 2:
            return windows
        try:
            lines = content.splitlines()
            tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", description))
            tokens |= {t for t in re.findall(r"[\"'`]([^\"'`]{4,60})[\"'`]", description)}
            specific = {t for t in tokens
                        if ("_" in t or re.search(r"[a-z][A-Z]", t) or re.search(r"\d", t) or "." in t or " " in t)
                        and 0 < content.count(t) <= 40}
            if not specific:
                return windows
            chosen = [windows[0]]
            for w in windows[1:]:
                segment = "\n".join(lines[w[0] - 1:w[1]])
                if any(t in segment for t in specific):
                    chosen.append(w)
            return chosen if len(chosen) > 1 or any(t in "\n".join(lines[:windows[0][1]]) for t in specific) else windows
        except re.error:
            return windows

    def _usage_note(self, rel: str) -> str:
        """Bu Python dosyasından ad içe aktaran diğer dosyaları bulur (etki analizi).

        Modele "şu dosyalar senin şu adlarını kullanıyor" bilgisi verilir; böylece imzaları habersizce bozmaz.

        Args:
            rel: Değiştirilecek dosya.

        Returns:
            str: Prompt notu (kullanan yoksa boş).
        """
        if not rel.endswith(".py"):
            return ""
        module = rel[:-3].replace("/", ".")
        if module.endswith(".__init__"):
            module = module[: -len(".__init__")]
        stem = module.rsplit(".", 1)[-1]
        pattern = re.compile(
            rf"^\s*from\s+(?:[\w.]*\.)?{re.escape(stem)}\s+import\s+\(?([\w\s,]+)\)?", re.MULTILINE)
        attr = re.compile(rf"\b{re.escape(stem)}\.(\w+)")
        users: List[str] = []
        for other, text in self.files.items():
            if other == rel or not other.endswith(".py"):
                continue
            names: Set[str] = set()
            for match in pattern.finditer(text):
                names.update(n.split(" as ")[0].strip() for n in match.group(1).split(",") if n.strip())
            if re.search(rf"^\s*import\s+(?:[\w.]*\.)?{re.escape(stem)}\b", text, re.MULTILINE):
                names.update(attr.findall(text))
            names.discard("")
            if names:
                users.append(f"- {other}: {', '.join(sorted(names)[:12])}")
            if len(users) >= 12:
                break
        if not users:
            return ""
        return ("ETKİ ANALİZİ — bu dosyadaki şu adlar başka dosyalarda kullanılıyor; adlarını/imzalarını bozma "
                "(değişmesi gerekiyorsa uyumlu kal):\n" + "\n".join(users) + "\n\n")

    async def modify_file(self, change: Dict[str, Any]) -> bool:
        """Bir dosyayı SEARCH/REPLACE yamalarıyla günceller.

        Args:
            change: Değişiklik.

        Returns:
            bool: Dosya değiştiyse True.
        """
        rel = change["path"]
        original = self.files[rel]
        content = original
        related = self._related_context(change, 6000)
        others = "\n".join(f"- [{c['action']}] {c['path']}: {c['description'][:160]}" for c in self.changes if c["path"] != rel)
        all_windows = self._windows(content)
        windows = self._relevant_windows(content, all_windows, change["description"])
        if len(windows) < len(all_windows):
            await self.emit("info", f"{rel}: {len(all_windows)} parçadan ilgili {len(windows)} tanesi işlenecek "
                                    "(açıklamadaki adlara göre).", rel, {"windows": len(windows)})
        total_applied = 0
        original_len = len(original.splitlines())
        added_names: List[str] = []
        usage_note = self._usage_note(rel)
        for w_index, (w_start, w_end) in enumerate(windows, start=1):
            await self.checkpoint()
            failed_feedback = ""
            # Önceki pencerelerdeki yamalar satır sayısını değiştirmiş olabilir: pencereyi kaydır.
            shift = len(content.splitlines()) - original_len
            start = max(1, w_start + shift)
            base_len = len(content.splitlines())
            for attempt in range(MAX_PATCH_RETRIES + 1):
                lines = content.splitlines()
                if len(windows) > 1:
                    end_now = min(len(lines), w_end + shift + (len(lines) - base_len))
                else:
                    start, end_now = 1, len(lines)
                segment = "\n".join(f"{i:5d}| {l}" for i, l in enumerate(lines[start - 1:end_now], start=start))
                where = (f"Dosyanın {start}-{end_now}. satırları gösteriliyor (toplam {len(lines)} satır, pencere "
                         f"{w_index}/{len(windows)}). Yalnızca BU bölümdeki değişiklikleri ver."
                         if len(windows) > 1 else f"Dosyanın tamamı ({len(lines)} satır).")
                done_note = ""
                if len(windows) > 1 and w_index > 1:
                    done_note = ("ÖNCEKİ PARÇALARDA BU DOSYAYA ZATEN EKLENENLER (tekrar ekleme): "
                                 + (", ".join(dict.fromkeys(added_names)) if added_names else "yok")
                                 + (f"; toplam {total_applied} yama uygulandı." if total_applied else ".") + "\n\n")
                user = (f"KULLANICININ İSTEĞİ:\n{self.prompt[:4000]}\n\nGENEL PLAN: {self.change_summary}\n"
                        f"Diğer dosyalardaki değişiklikler:\n{others or '-'}\n\n"
                        f"BU DOSYA: {rel}\nBu dosyada yapılacak: {change['description']}\n\n"
                        + done_note
                        + usage_note
                        + (f"İlgili dosyaların imzaları:\n{related}\n\n" if related else "")
                        + f"{where} Satır numaraları yalnızca referanstır, SEARCH'e yazma.\n```\n{segment}\n```"
                        + (f"\n\n{failed_feedback}" if failed_feedback else ""))
                reply, _ = await self.llm_call(PATCH_SYSTEM, user, max_tokens=min(8192, max(2048, self.budget // 2)),
                                               temperature=0.1)
                blocks = parse_search_replace(reply)
                if not blocks:
                    if "DEĞİŞİKLİK YOK" in reply.upper() or "DEGISIKLIK YOK" in reply.upper():
                        break
                    failed_feedback = "Önceki yanıtında geçerli SEARCH/REPLACE bloğu yoktu. Biçime tam uy."
                    continue
                new_content = content
                failed: List[str] = []
                rejected: List[str] = []
                applied = 0
                window_added: List[str] = []
                for search, replace in blocks:
                    if _MARKER_RE.search(replace):
                        rejected.append("REPLACE içinde yama işaretçisi (<<<<<<< / ======= / >>>>>>>) vardı")
                        continue
                    dups = duplicate_definitions(new_content, search, replace)
                    if dups:
                        # Zaten var olan tanımı yeniden ekleyen blok: atla (önceki pencerede eklenmiş).
                        await self.emit("patch", f"{rel}: zaten var olan tanım tekrar eklenmek istendi, atlandı: "
                                                 f"{', '.join(dups[:5])}", rel, {"ok": True, "skipped_duplicate": dups})
                        continue
                    patched = apply_search_replace(new_content, search, replace)
                    if patched is None:
                        failed.append(search)
                    else:
                        new_content = patched
                        applied += 1
                        window_added += [n for _k, n in _definitions(replace) if (_k, n) not in _definitions(search)]
                problem = structure_issue(rel, content, new_content) if applied else None
                if problem:
                    await self.emit("patch", f"{rel}: yama dosya yapısını bozdu ({problem}), geri alındı "
                                             f"(deneme {attempt + 1}).", rel, {"ok": False, "reverted": True})
                    failed_feedback = (f"Önceki yaman dosyayı bozdu: {problem}. Bu bölüm için eksiksiz ve dengeli "
                                       "blokları yeniden ver.")
                    continue
                if rel.endswith(".py") and applied and check_syntax(rel, new_content) and not check_syntax(rel, content):
                    err = check_syntax(rel, new_content)[0]
                    await self.emit("patch", f"{rel}: yama sözdizimini bozdu, geri alındı (deneme {attempt + 1}).", rel,
                                    {"ok": False, "reverted": True})
                    failed_feedback = (f"Önceki yaman Python sözdizimini bozdu: satır {err.line}: {err.message}. "
                                       "Bu bölüm için düzeltilmiş blokları yeniden ver.")
                    continue
                if applied:
                    content = new_content
                    total_applied += applied
                    added_names += window_added
                    await self.emit("patch", f"{rel}: {applied}/{len(blocks)} yama bloğu uygulandı"
                                             + (f" (pencere {w_index}/{len(windows)})" if len(windows) > 1 else "") + ".",
                                    rel, {"ok": True, "applied": applied, "blocks": len(blocks)})
                if rejected and not failed and not applied:
                    failed_feedback = "Önceki yanıtın reddedildi: " + "; ".join(dict.fromkeys(rejected)) + ". Düzgün bloklar ver."
                    continue
                if not failed:
                    break
                preview = "\n\n".join(f"<<<<<<< SEARCH\n{s[:600]}\n=======" for s in failed[:4])
                failed_feedback = (f"Şu {len(failed)} SEARCH bloğu dosyada birebir bulunamadı (uygulananlar korundu):\n"
                                   f"{preview}\nYalnızca bu değişiklikler için, yukarıdaki GÜNCEL içerikten birebir "
                                   "kopyalanmış SEARCH satırlarıyla yeni bloklar ver.")
                await self.emit("patch", f"{rel}: {len(failed)} yama bloğu eşleşmedi, yeniden isteniyor.", rel,
                                {"ok": False, "failed": len(failed)})
        if total_applied == 0 and len(original.splitlines()) <= FULL_REWRITE_MAX_LINES:
            content = await self._guarded_rewrite(change, original) or original
        if content == original:
            await self.emit("warning", f"{rel}: değişiklik uygulanamadı veya gerekmedi; dosya aynen korundu.", rel, {})
            return False
        self.write_file(rel, content)
        return True

    async def _guarded_rewrite(self, change: Dict[str, Any], original: str) -> Optional[str]:
        """Yamalar tutmadığında küçük dosyayı korumalı biçimde yeniden yazdırır.

        Yeni içerik; kırpılmış görünüyorsa, yeni placeholder içeriyorsa ya da dosyanın büyük kısmını
        (açıkça istenmeden) kaybettiyse reddedilir.

        Args:
            change: Değişiklik.
            original: Orijinal içerik.

        Returns:
            Optional[str]: Kabul edilen yeni içerik veya None.
        """
        rel = change["path"]
        user = (f"KULLANICININ İSTEĞİ:\n{self.prompt[:4000]}\n\nBU DOSYA: {rel}\nYapılacak: {change['description']}\n\n"
                f"Mevcut içerik:\n```\n{original}\n```\nDosyanın GÜNCELLENMİŞ halini EKSİKSİZ yaz: değişmeyen kısımlar "
                "dahil her satır yer almalı. Placeholder, '...' veya 'geri kalanı aynı' yazma. Yalnızca tek kod bloğu ver.")
        system = "Sen titiz bir yazılım mühendisisin. Dosyayı eksiksiz, değişmeyen kodu koruyarak yeniden yazarsın."
        reply, _ = await self.llm_call(system, user, max_tokens=min(8192, max(2048, self.budget // 2)), temperature=0.1)
        new = strip_code_fences(reply)
        old_lines, new_lines = len(original.splitlines()), len(new.splitlines())
        deletion_requested = bool(re.search(r"\b(sil|kaldır|çıkar|remove|delete)", change["description"], re.I))
        if new_lines < old_lines * 0.9 and not deletion_requested:
            await self.emit("warning", f"{rel}: yeniden yazım reddedildi ({old_lines} → {new_lines} satır; içerik kaybı riski).", rel, {})
            return None
        if len(scan_placeholders(rel, new)) > len(scan_placeholders(rel, original)):
            await self.emit("warning", f"{rel}: yeniden yazım reddedildi (placeholder/kısaltma içeriyor).", rel, {})
            return None
        if rel.endswith(".py") and check_syntax(rel, new) and not check_syntax(rel, original):
            await self.emit("warning", f"{rel}: yeniden yazım reddedildi (sözdizimi hatası).", rel, {})
            return None
        problem = structure_issue(rel, original, new)
        if problem:
            await self.emit("warning", f"{rel}: yeniden yazım reddedildi ({problem}).", rel, {})
            return None
        await self.emit("rewrite", f"{rel}: yamalar tutmadı; dosya korumalı biçimde yeniden yazıldı.", rel, {})
        return new

    # -- doğrulama -----------------------------------------------------------------

    @staticmethod
    def _issue_keys(issues: List[Issue]) -> Set[Tuple[str, str]]:
        """Bulguları karşılaştırma anahtarlarına çevirir (satır numarası hariç).

        Args:
            issues: Bulgular.

        Returns:
            Set[Tuple[str, str]]: (tür, mesaj) kümesi.
        """
        return {(i.kind, re.sub(r"satır \d+", "", i.message)) for i in issues}

    def _py_issues(self, files: Dict[str, str], rel: str) -> List[Issue]:
        """Bir Python dosyasının sözdizimi + import bulgularını döndürür.

        Args:
            files: Proje dosyaları.
            rel: Yol.

        Returns:
            List[Issue]: Bulgular.
        """
        content = files.get(rel, "")
        issues = check_syntax(rel, content)
        return issues or check_imports(rel, content, files)

    async def validate_changes(self) -> None:
        """Yalnızca değişiklikle ortaya çıkan sözdizimi/import sorunlarını bulur ve onarır."""
        repairer = Repairer(self.llm, self.emit)
        py_files = [p for p in self.files if p.endswith(".py")]
        fixed = failed = 0
        checked = 0
        for rel in sorted(py_files):
            await self.checkpoint()
            before = self._issue_keys(self._py_issues(self.originals, rel)) if rel in self.originals else set()
            now = self._py_issues(self.files, rel)
            new_issues = [i for i in now if (i.kind, re.sub(r"satır \d+", "", i.message)) not in before]
            touched = rel in self.applied
            if not touched and not new_issues:
                continue
            checked += 1
            await self.emit("ast" if not any(i.kind == "import" for i in new_issues) else "imports",
                            f"{rel}: {'temiz' if not new_issues else f'{len(new_issues)} yeni sorun'}", rel,
                            {"ok": not new_issues, "issues": [i.to_dict() for i in new_issues[:20]]})
            if touched:
                new_todos = len(scan_placeholders(rel, self.files[rel])) - len(scan_placeholders(rel, self.originals.get(rel, "")))
                if new_todos > 0:
                    await self.emit("todo", f"{rel}: {new_todos} yeni TODO/placeholder", rel, {"ok": False})
            if new_issues:
                outcome = await repairer.repair(self.project_dir, rel, self.files, self.strict,
                                                self._related_context({"path": rel, "depends_on": list(self.applied)}, 4000))
                remaining = [i for i in self._py_issues(self.files, rel)
                             if (i.kind, re.sub(r"satır \d+", "", i.message)) not in before]
                if not remaining:
                    fixed += 1
                    self.applied.setdefault(rel, "modified")
                    await self.emit("info", f"{rel} onarıldı ({outcome.rounds} tur).", rel, {})
                else:
                    failed += 1
                    await self.emit("warning", f"{rel}: {len(remaining)} sorun giderilemedi.", rel,
                                    {"issues": [i.to_dict() for i in remaining[:20]]})
        tr = {"modified": "değişen", "created": "yeni", "deleted": "silinen"}
        counts = ", ".join(f"{sum(1 for x in self.applied.values() if x == k)} {v}" for k, v in tr.items()
                           if any(x == k for x in self.applied.values()))
        self.summary.append(f"Uygulanan değişiklik: {len(self.applied)} dosya ({counts})")
        self.summary.append(f"Doğrulama: {checked} Python dosyası denetlendi, {fixed} onarıldı, {failed} sorunlu kaldı")
        self.summary.append("Güvenlik: yüklenen proje çalıştırılmadı (yalnızca statik denetim)")
        await self.emit("sandbox", "Yüklenen proje güvenlik nedeniyle çalıştırılmadı; yalnızca statik denetim yapıldı.",
                        None, {"skipped": True})

    # -- teslim --------------------------------------------------------------------

    def report_markdown(self, status: str) -> str:
        """Değişiklik raporunu üretir.

        Args:
            status: Son durum.

        Returns:
            str: Markdown.
        """
        statuses = run_change_status(self.run_dir)
        changed = sorted((p, s) for p, s in statuses.items() if s != "unchanged")
        icons = {"modified": "✏️", "created": "🆕", "deleted": "🗑️"}
        tr = {"modified": "değişti", "created": "yeni", "deleted": "silindi"}
        status_tr = {"completed": "tamamlandı", "failed": "başarısız", "cancelled": "iptal edildi"}.get(status, status)
        lines = [f"# {self.name} — değişiklik raporu", "", f"**Durum:** {status_tr}", "",
                 f"**İstek:** {self.prompt.strip()[:2000]}", "", f"**Özet:** {self.change_summary or '-'}", ""]
        if self.plan.get("run_instructions"):
            lines += [f"**Çalıştırma:** {self.plan['run_instructions']}", ""]
        lines.append("## Değişen dosyalar")
        for path, state in changed:
            desc = next((c["description"] for c in self.changes if c["path"] == path), "")
            lines.append(f"- {icons.get(state, '')} `{path}` ({tr.get(state, state)}){' — ' + desc[:300] if desc else ''}")
        if not changed:
            lines.append("- (değişiklik yok)")
        lines += ["", "## Doğrulama", *[f"- {s}" for s in self.summary]]
        return "\n".join(lines) + "\n"

    async def package(self, status: str) -> Optional[Path]:
        """Güncellenmiş projeyi paketler ve rapor + diff ekler.

        Args:
            status: Son durum.

        Returns:
            Optional[Path]: ZIP yolu.
        """
        zip_path = await super().package(status)
        if zip_path is None:
            return None
        try:
            report = self.report_markdown(status)
            diff = run_diff(self.run_dir)
            (self.run_dir / "RAPOR.md").write_text(report, encoding="utf-8")
            (self.run_dir / "fark.diff").write_text(diff, encoding="utf-8")
            with zipfile.ZipFile(zip_path, "a", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("_degisiklikler/RAPOR.md", report)
                archive.writestr("_degisiklikler/fark.diff", diff)
        except (OSError, zipfile.BadZipFile) as exc:
            await self.emit("warning", f"Rapor pakete eklenemedi: {exc}", None, {})
        return zip_path

    def chat_summary(self, run_id: int) -> str:
        """Sohbete yazılacak özet mesajı üretir.

        Args:
            run_id: Çalıştırma kimliği.

        Returns:
            str: Markdown.
        """
        status = getattr(self, "result_status", "failed")
        error = getattr(self, "result_error", None)
        statuses = run_change_status(self.run_dir)
        changed = sorted((p, s) for p, s in statuses.items() if s != "unchanged")
        icons = {"modified": "✏️", "created": "🆕", "deleted": "🗑️"}
        head = {"completed": "✅ Proje güncellendi.", "cancelled": "⏹ Güncelleme iptal edildi.",
                "failed": "⚠️ Güncelleme tamamlanamadı."}.get(status, status)
        lines = [f"**{head}**", ""]
        if self.change_summary:
            lines += [self.change_summary, ""]
        if error:
            lines += [f"Hata: {error}", ""]
        if changed:
            lines.append(f"**Değişen dosyalar ({len(changed)}):**")
            for path, state in changed[:40]:
                desc = next((c["description"] for c in self.changes if c["path"] == path), "")
                lines.append(f"- {icons.get(state, '')} `{path}`" + (f" — {desc[:160]}" if desc else ""))
            if len(changed) > 40:
                lines.append(f"- … ve {len(changed) - 40} dosya daha")
            lines.append("")
        if self.summary:
            lines += ["**Doğrulama:**", *[f"- {s}" for s in self.summary], ""]
        if changed:
            lines.append(f"📦 [Güncellenmiş projeyi indir (.zip)](/api/agent/runs/{run_id}/download?format=zip) · "
                         f"🔍 [Değişiklik farkı (.diff)](/api/agent/runs/{run_id}/download?format=diff)")
        return "\n".join(lines)

