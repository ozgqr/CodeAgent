# FILE: backend/long_project_engine.py
"""Otonom yazılım geliştirme motoru (LongProjectEngine) ve çalıştırma yöneticisi.

Akış: Planlama (JSON) → bağımlılık sırasıyla dosya üretimi (token bütçesine göre parçalama,
kesilen çıktıda en fazla 5 tur otomatik devam + merge_overlap) → eksik dosya tamamlama →
doğrulama ve yama onarımı → ZIP/TXT paketleme → (opsiyonel) e-posta raporu.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import math
import re
import shutil
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy import select

from backend.database import (DATA_DIR, AgentEventRow, AgentRun, Chat, Message, agent_event_to_dict, agent_run_to_dict,
                              get_all_settings, session_scope, utcnow)
from backend.llm_client import LLMClient, LLMError, count_tokens, extract_json, make_client
from backend.notifier import Notifier, NotifierError, ProjectReport, SmtpConfig, get_public_base_url, send_ntfy
from backend.project_merger import ProjectMerger, build_tree, safe_relpath
from backend.validator import (Repairer, blocking_issues, run_sandbox, static_check,
                               strip_code_fences)

logger = logging.getLogger("ai_studio.engine")

DEFAULT_TOKEN_BUDGET: int = 15_000
MAX_CONTINUE_ROUNDS: int = 5
MAX_PLAN_FILES: int = 60
# Hiyerarşik (modül → dosya) planlamada üst sınırlar: büyük projeler tek planlama çağrısına sığmaz.
MAX_HIER_PLAN_FILES: int = 200
MAX_PLAN_MODULES: int = 14
MAX_FILES_PER_MODULE: int = 25
TOKENS_PER_LINE: int = 11
RUNS_DIR: Path = DATA_DIR / "runs"

EmitFn = Callable[[str, str, Optional[str], Dict[str, Any]], Awaitable[None]]


class PlanParseError(LLMError):
    """Model cevap verdi ama geçerli bir plan çıkarılamadı (ağ/kota hatalarından ayrı tutulur)."""


class RunCancelled(Exception):
    """Kullanıcı çalıştırmayı iptal ettiğinde fırlatılır."""


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------

def slugify(text: str, fallback: str = "proje") -> str:
    """Metni dosya sistemi dostu kısa ada çevirir.

    Args:
        text: Kaynak metin.
        fallback: Boş kalırsa kullanılacak ad.

    Returns:
        str: Slug.
    """
    try:
        table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.translate(table)).strip("-").lower()
        return slug[:48] or fallback
    except Exception:
        return fallback


def merge_overlap(existing: str, addition: str, max_overlap: int = 80) -> str:
    """İki metni, birincinin sonu ile ikincinin başındaki tekrar eden satırları atarak birleştirir.

    Ayrıca birinci metnin son satırı yarıda kesilmişse ve ikinci metin o satırla başlıyorsa,
    yarım satır tam satırla değiştirilir.

    Args:
        existing: Önceki metin.
        addition: Eklenecek metin.
        max_overlap: Aranacak azami örtüşme satırı.

    Returns:
        str: Birleştirilmiş metin.
    """
    try:
        if not existing.strip():
            return addition
        if not addition.strip():
            return existing
        a_lines = existing.rstrip("\n").split("\n")
        b_lines = addition.strip("\n").split("\n")
        best = 0
        limit = min(max_overlap, len(a_lines), len(b_lines))
        for k in range(limit, 0, -1):
            tail = [l.strip() for l in a_lines[-k:]]
            head = [l.strip() for l in b_lines[:k]]
            if tail == head and any(t for t in tail):
                best = k
                break
        if best:
            b_lines = b_lines[best:]
        else:
            last = a_lines[-1]
            first = b_lines[0]
            if last.strip() and first.strip().startswith(last.strip()) and len(first.strip()) > len(last.strip()):
                a_lines = a_lines[:-1]
            else:
                # Tek satırlık, boşluk farkı olmayan kısmi tekrarları tara (ör. son 3 satır ortada).
                for k in range(min(20, len(b_lines)), 2, -1):
                    window = [l.strip() for l in b_lines[:k]]
                    joined = "\n".join(window)
                    if joined and joined in "\n".join(l.strip() for l in a_lines[-60:]):
                        b_lines = b_lines[k:]
                        break
        return "\n".join(a_lines + b_lines).rstrip() + "\n"
    except Exception as exc:
        logger.error("merge_overlap error: %s", exc)
        return existing.rstrip("\n") + "\n" + addition


def looks_truncated(text: str, path: str) -> bool:
    """Çıktının yarıda kesilmiş olup olmadığını sezgisel olarak belirler.

    Args:
        text: Üretilen içerik.
        path: Dosya yolu (dile göre kontrol).

    Returns:
        bool: Kesik görünüyorsa True.
    """
    try:
        stripped = text.rstrip()
        if not stripped:
            return True
        if stripped.count("```") % 2 == 1:
            return True
        if path.endswith(".py"):
            try:
                ast.parse(stripped)
                return False
            except SyntaxError as exc:
                total = len(stripped.splitlines())
                return (exc.lineno or 0) >= total - 2 or "EOF" in str(exc.msg)
        if path.endswith((".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".cpp", ".cs", ".go", ".rs", ".json", ".css")):
            opens = stripped.count("{") + stripped.count("(") + stripped.count("[")
            closes = stripped.count("}") + stripped.count(")") + stripped.count("]")
            return opens - closes > 1
        if path.endswith((".html", ".htm")):
            return "<html" in stripped.lower() and "</html>" not in stripped.lower()
        return False
    except Exception:
        return False


def signature_summary(path: str, content: str, max_lines: int = 60) -> str:
    """Bir dosyanın genel API imzalarını kısa özet olarak çıkarır.

    Python için AST (sınıf/fonksiyon imzaları + docstring ilk satırı), diğer diller için
    export/class/function satırları kullanılır.

    Args:
        path: Dosya yolu.
        content: İçerik.
        max_lines: Azami satır.

    Returns:
        str: Özet.
    """
    out: List[str] = []
    try:
        if path.endswith(".py"):
            tree = ast.parse(content)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
                    out.append(f"{prefix} {node.name}({ast.unparse(node.args)}){ret}")
                elif isinstance(node, ast.ClassDef):
                    bases = ", ".join(ast.unparse(b) for b in node.bases)
                    out.append(f"class {node.name}({bases}):" if bases else f"class {node.name}:")
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                                not item.name.startswith("_") or item.name == "__init__"):
                            prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
                            ret = f" -> {ast.unparse(item.returns)}" if item.returns else ""
                            out.append(f"    {prefix} {item.name}({ast.unparse(item.args)}){ret}")
                        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                            out.append(f"    {item.target.id}: {ast.unparse(item.annotation)}")
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    line = ast.unparse(node).split("\n")[0]
                    if re.match(r"^[A-Z_][A-Z0-9_]*\s*[:=]", line):
                        out.append(line[:120])
        else:
            for line in content.splitlines():
                s = line.strip()
                if re.match(r"^(export\s|module\.exports|public\s|class\s|interface\s|type\s|function\s|def\s|func\s|pub\s|fn\s)", s):
                    out.append(s[:160])
    except SyntaxError:
        out = [l for l in content.splitlines() if re.match(r"^\s*(class|def|async def)\s", l)]
    except Exception as exc:
        logger.debug("Signature summary error: %s", exc)
    return "\n".join(out[:max_lines]) or "(özetlenecek genel API yok)"


def topo_sort(files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Dosyaları `depends_on` ilişkisine göre sıralar (döngü varsa plan sırası korunur).

    Args:
        files: Plan dosya tanımları.

    Returns:
        List[Dict[str, Any]]: Sıralı liste.
    """
    try:
        by_path = {f["path"]: f for f in files}
        order: List[Dict[str, Any]] = []
        state: Dict[str, int] = {}

        def visit(path: str) -> None:
            """DFS ziyareti.

            Args:
                path: Dosya yolu.
            """
            if state.get(path) == 2:
                return
            if state.get(path) == 1:
                return  # döngü: yok say
            state[path] = 1
            for dep in by_path[path].get("depends_on", []):
                if dep in by_path:
                    visit(dep)
            state[path] = 2
            order.append(by_path[path])

        for f in files:
            visit(f["path"])
        return order
    except Exception as exc:
        logger.error("Topological sort error: %s", exc)
        return files


def normalize_plan(raw: Any, fallback_name: str, max_files: int = MAX_PLAN_FILES) -> Dict[str, Any]:
    """Model planını doğrular ve eksik alanları tamamlar.

    Args:
        raw: Ayrıştırılmış JSON.
        fallback_name: Ad yoksa kullanılacak ad.
        max_files: En fazla dosya sayısı.

    Returns:
        Dict[str, Any]: Normalize plan.

    Raises:
        ValueError: Geçerli dosya yoksa.
    """
    if not isinstance(raw, dict):
        raise ValueError("Plan JSON nesnesi değil.")
    files: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for item in raw.get("files") or []:
        if not isinstance(item, dict):
            continue
        path = safe_relpath(str(item.get("path") or item.get("file") or ""))
        if not path or path in seen:
            continue
        seen.add(path)
        try:
            est = int(item.get("estimated_lines") or item.get("lines") or 120)
        except (TypeError, ValueError):
            est = 120
        deps = [d for d in (safe_relpath(str(x)) for x in (item.get("depends_on") or [])) if d]
        api = item.get("public_api") or []
        files.append({"path": path, "purpose": str(item.get("purpose") or item.get("description") or ""),
                      "estimated_lines": max(5, min(est, 4000)), "depends_on": deps,
                      "public_api": [str(a) for a in api] if isinstance(api, list) else [str(api)]})
    if not files:
        raise ValueError("Planda dosya bulunamadı.")
    files = files[:max_files]
    entry = safe_relpath(str(raw.get("entry_point") or "")) or ""
    if entry not in seen:
        entry = next((f["path"] for f in files if Path(f["path"]).name in ("main.py", "app.py", "index.js", "main.js")), entry)
    return {"name": slugify(str(raw.get("name") or fallback_name)), "summary": str(raw.get("summary") or ""),
            "language": str(raw.get("language") or ""), "entry_point": entry,
            "run_instructions": str(raw.get("run_instructions") or ""), "files": topo_sort(files)}


# ---------------------------------------------------------------------------
# Çalıştırma kontrolü
# ---------------------------------------------------------------------------

class RunControl:
    """Duraklatma/devam/iptal durumunu tutar."""

    def __init__(self) -> None:
        """Çalışır durumda başlatır."""
        self.resume_event = asyncio.Event()
        self.resume_event.set()
        self.cancelled = False

    def pause(self) -> None:
        """Bir sonraki kontrol noktasında duraklatır."""
        self.resume_event.clear()

    def resume(self) -> None:
        """Devam ettirir."""
        self.resume_event.set()

    def cancel(self) -> None:
        """İptal eder (duraklatılmışsa da uyandırır)."""
        self.cancelled = True
        self.resume_event.set()

    @property
    def paused(self) -> bool:
        """Duraklatılmış mı.

        Returns:
            bool: Durum.
        """
        return not self.resume_event.is_set()


# ---------------------------------------------------------------------------
# Motor
# ---------------------------------------------------------------------------

class LongProjectEngine:
    """Tek bir ajan çalıştırmasını uçtan uca yürütür."""

    def __init__(self, run_id: int, prompt: str, name: str, strict: bool, send_email: bool,
                 settings: Dict[str, Any], llm: LLMClient, control: RunControl, emit: EmitFn,
                 update: Callable[..., Awaitable[None]]) -> None:
        """Motoru yapılandırır.

        Args:
            run_id: Çalıştırma kimliği.
            prompt: Spesifikasyon/istek.
            name: Proje adı.
            strict: Strict mod.
            send_email: Bitince e-posta.
            settings: Etkin ayarlar.
            llm: LLM istemcisi.
            control: Duraklat/iptal kontrolü.
            emit: Olay yayınlayıcı.
            update: Çalıştırma alanlarını güncelleyen geri çağrı.
        """
        self.run_id = run_id
        self.prompt = prompt
        self.name = slugify(name)
        self.strict = strict
        self.send_email = send_email
        self.settings = settings
        self.llm = llm
        self.control = control
        self.emit = emit
        self.update = update
        self.budget = max(4000, int(settings.get("chunk_token_budget") or DEFAULT_TOKEN_BUDGET))
        self.run_dir = RUNS_DIR / str(run_id)
        # ZIP içindeki kök klasör adı (None → proje adı). Güncelleme modunda yüklenen projenin kök adı kullanılır.
        self.zip_top: Optional[str] = None
        self.project_dir = self.run_dir / "project"
        self.files: Dict[str, str] = {}
        self.plan: Dict[str, Any] = {}
        self.summary: List[str] = []
        self.started = time.monotonic()

    # -- kontrol ---------------------------------------------------------------

    async def checkpoint(self) -> None:
        """Duraklatıldıysa bekler, iptal edildiyse RunCancelled fırlatır.

        Raises:
            RunCancelled: İptal edildiyse.
        """
        if self.control.paused:
            await self.update(status="paused")
            await self.emit("info", "Çalıştırma duraklatıldı.", None, {})
            await self.control.resume_event.wait()
            if not self.control.cancelled:
                await self.update(status=self._phase)
                await self.emit("info", "Çalıştırma devam ediyor.", None, {})
        if self.control.cancelled:
            raise RunCancelled()

    _phase: str = "planning"

    async def set_phase(self, phase: str, progress: Optional[float] = None) -> None:
        """Aşama ve ilerlemeyi günceller.

        Args:
            phase: Yeni aşama.
            progress: Yüzde (opsiyonel).
        """
        self._phase = phase
        fields: Dict[str, Any] = {"status": phase}
        if progress is not None:
            fields["progress"] = progress
        await self.update(**fields)

    async def llm_call(self, system: str, user: str, max_tokens: int, temperature: float = 0.2) -> tuple[str, Optional[str]]:
        """Kontrol noktalı LLM çağrısı.

        Args:
            system: Sistem istemi.
            user: Kullanıcı istemi.
            max_tokens: Azami çıktı.
            temperature: Sıcaklık.

        Returns:
            tuple[str, Optional[str]]: (içerik, bitiş nedeni).
        """
        await self.checkpoint()
        result = await self.llm.complete([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                         temperature=temperature, max_tokens=max_tokens)
        if not result.content.strip() and result.reasoning.strip():
            # Bazı düşünen modeller asıl cevabı düşünme alanına yazar veya sınır düşünmede tükenir.
            logger.warning("Model returned no content; using reasoning text (finish: %s)", result.finish_reason)
            return result.reasoning, result.finish_reason
        return result.content, result.finish_reason

    # -- ana akış ----------------------------------------------------------------

    async def run(self) -> str:
        """Çalıştırmayı yürütür.

        Returns:
            str: Son durum (completed | failed | cancelled).
        """
        status = "failed"
        error: Optional[str] = None
        try:
            self.project_dir.mkdir(parents=True, exist_ok=True)
            await self.set_phase("planning", 1)
            self.plan = await self.generate_plan()
            await self.update(plan=self.plan, total_files=len(self.plan["files"]), name=self.plan["name"])
            self.name = self.plan["name"]
            await self.set_phase("generating", 5)
            await self.generate_all()
            await self.complete_missing()
            await self.set_phase("validating", 80)
            await self.validate_project()
            status = "completed"
        except RunCancelled:
            status = "cancelled"
            error = "Kullanıcı tarafından iptal edildi."
            await self.emit("warning", "Çalıştırma iptal edildi. O ana kadar üretilen dosyalar indirilebilir.", None, {})
        except LLMError as exc:
            error = f"LLM hatası: {exc}"
            await self.emit("error", error, None, {})
        except Exception as exc:
            logger.exception("Agent run failed")
            error = f"{type(exc).__name__}: {exc}"
            await self.emit("error", f"Kritik hata: {error}", None, {})
        zip_path = await self.package(status)
        await self.notify(status, error, zip_path)
        await self.update(status=status, error=error, finished_at=utcnow(),
                          progress=100 if status == "completed" else None)
        self.result_status, self.result_error = status, error
        await self.emit("done", f"Çalıştırma sona erdi: {status}", None, {"status": status})
        return status

    def chat_summary(self, run_id: int) -> str:
        """Yeni proje çalıştırması bitince sohbete yazılacak özet (Markdown).

        Args:
            run_id: Çalıştırma kimliği.

        Returns:
            str: Markdown metin.
        """
        status = getattr(self, "result_status", "failed")
        error = getattr(self, "result_error", None)
        head = {"completed": "✅ Proje hazır.", "cancelled": "⏹ Çalıştırma iptal edildi.",
                "failed": "⚠️ Proje tamamlanamadı."}.get(status, status)
        plan = self.plan or {}
        lines = [f"**{head}** `{plan.get('name', self.name)}`", ""]
        if plan.get("summary"):
            lines += [str(plan["summary"]), ""]
        if error:
            lines += [f"Hata: {error}", ""]
        lines.append(f"- Dosya: {len(self.files)}" + (f" / plan: {len(plan.get('files', []))}" if plan.get("files") else ""))
        if plan.get("entry_point"):
            lines.append(f"- Giriş noktası: `{plan['entry_point']}`")
        if plan.get("run_instructions"):
            lines.append(f"- Çalıştırma: `{plan['run_instructions']}`")
        lines.append(f"- Süre: {time.monotonic() - self.started:.0f} sn")
        if self.summary:
            lines += ["", "**Doğrulama:**", *[f"- {s}" for s in self.summary]]
        if self.files:
            lines += ["", f"📦 [Projeyi indir (.zip)](/api/agent/runs/{run_id}/download?format=zip) · "
                          f"📄 [Tek dosya (.txt)](/api/agent/runs/{run_id}/download?format=txt)"]
        return "\n".join(lines)

    async def generate_plan(self) -> Dict[str, Any]:
        """Kullanıcının isteğinden yapılandırılmış JSON planı çıkarır.

        Önce tek çağrılı plan denenir. Plan üretilemezse (büyük projelerde JSON yarıda kesilir) ya da dosya sınırına
        dayanırsa hiyerarşik planlamaya geçilir: önce modül sözleşmesi, sonra her modül için ayrı dosya planı.

        Returns:
            Dict[str, Any]: Normalize plan.

        Raises:
            LLMError: Plan üretilemezse.
        """
        try:
            plan = await self._single_shot_plan()
        except PlanParseError as exc:
            await self.emit("info", f"Tek çağrılı plan üretilemedi ({exc}); hiyerarşik planlamaya geçiliyor.", None, {})
            return await self._hierarchical_plan()
        if len(plan["files"]) >= MAX_PLAN_FILES:
            await self.emit("info", f"Plan {MAX_PLAN_FILES} dosya sınırına ulaştı; proje büyük olduğu için "
                                    "hiyerarşik planlamaya geçiliyor.", None, {})
            try:
                return await self._hierarchical_plan()
            except PlanParseError as exc:
                await self.emit("warning", f"Hiyerarşik plan başarısız ({exc}); ilk plan kullanılıyor.", None, {})
        return plan

    async def _single_shot_plan(self) -> Dict[str, Any]:
        """Tek LLM çağrısıyla tam dosya planı.

        Returns:
            Dict[str, Any]: Normalize plan.

        Raises:
            LLMError: İki denemede de geçerli plan çıkmazsa.
        """
        system = (
            "Sen kıdemli bir yazılım mimarısın. İsteği eksiksiz, çalışır bir projeye dönüştürmek için dosya planı çıkar.\n"
            "YALNIZCA şu JSON'u döndür:\n"
            '{"name": "kisa-ad", "summary": "...", "language": "python", "entry_point": "main.py",\n'
            ' "run_instructions": "pip install -r requirements.txt && python main.py",\n'
            ' "files": [{"path": "pkg/module.py", "purpose": "...", "estimated_lines": 120,\n'
            '            "depends_on": ["pkg/other.py"], "public_api": ["def func(a: int) -> str", "class X"]}]}\n'
            "Kurallar: dosyaları bağımlılık sırasına göre listele; public_api diğer dosyaların kullanacağı tam imzaları "
            "içersin; README.md ve gerekiyorsa requirements.txt/package.json ekle; gereksiz dosya ekleme; "
            f"en fazla {MAX_PLAN_FILES} dosya. Python paketleri için __init__.py dosyalarını unutma."
        )
        last_error = ""
        for attempt in range(2):
            text, _ = await self.llm_call(system, f"İstek / spesifikasyon:\n{self.prompt}"
                                          + (f"\n\nÖnceki deneme geçersizdi: {last_error}. Yalnızca geçerli JSON ver." if last_error else ""),
                                          max_tokens=6000, temperature=0.2)
            try:
                plan = normalize_plan(extract_json(text), self.name)
                total = sum(f["estimated_lines"] for f in plan["files"])
                await self.emit("plan", f"Plan hazır: {len(plan['files'])} dosya, ~{total} satır. Giriş: {plan['entry_point'] or '-'}",
                                None, {"plan": plan})
                return plan
            except ValueError as exc:
                last_error = str(exc)
                await self.emit("warning", f"Plan ayrıştırılamadı (deneme {attempt + 1}): {exc}", None, {})
        raise PlanParseError(f"Geçerli bir proje planı üretilemedi: {last_error}")

    async def _hierarchical_plan(self) -> Dict[str, Any]:
        """Büyük projeler için iki aşamalı plan: modül sözleşmesi → modül başına dosya planı.

        Returns:
            Dict[str, Any]: Birleştirilmiş, normalize plan (en fazla MAX_HIER_PLAN_FILES dosya).

        Raises:
            LLMError: Modül sözleşmesi veya hiçbir modülün dosya planı üretilemezse.
        """
        arch_system = (
            "Sen kıdemli bir yazılım mimarısın. Büyük bir projeyi MODÜLLERE ayır. YALNIZCA şu JSON'u döndür:\n"
            '{"name": "kisa-ad", "summary": "...", "language": "python", "entry_point": "main.py",\n'
            ' "run_instructions": "...", "shared_files": ["README.md", "requirements.txt", "main.py"],\n'
            ' "modules": [{"name": "auth", "folder": "app/auth", "purpose": "...", '
            '"public_api": ["class AuthService", "def login(user: str, pw: str) -> Token"], "depends_on": ["db"]}]}\n'
            f"Kurallar: en fazla {MAX_PLAN_MODULES} modül; bağımlılık döngüsü olmasın; public_api diğer modüllerin "
            "kullanacağı tam imzaları içersin; shared_files kökteki ortak dosyalardır (giriş noktası, README, bağımlılıklar)."
        )
        contract: Optional[Dict[str, Any]] = None
        last_error = ""
        for attempt in range(2):
            await self.checkpoint()
            text, _ = await self.llm_call(arch_system, f"İstek / spesifikasyon:\n{self.prompt}"
                                          + (f"\n\nÖnceki deneme geçersizdi: {last_error}. Yalnızca geçerli JSON ver."
                                             if last_error else ""), max_tokens=5000, temperature=0.2)
            try:
                raw = extract_json(text)
                modules = [m for m in (raw.get("modules") or []) if isinstance(m, dict) and m.get("name")]
                if not modules:
                    raise ValueError("Modül listesi boş.")
                raw["modules"] = modules[:MAX_PLAN_MODULES]
                contract = raw
                break
            except (ValueError, AttributeError) as exc:
                last_error = str(exc)
                await self.emit("warning", f"Modül sözleşmesi ayrıştırılamadı (deneme {attempt + 1}): {exc}", None, {})
        if contract is None:
            raise PlanParseError(f"Modül sözleşmesi üretilemedi: {last_error}")
        modules = contract["modules"]
        await self.emit("plan", f"Mimari: {len(modules)} modül — " + ", ".join(str(m["name"]) for m in modules),
                        None, {"contract": contract})
        overview = "\n".join(
            f"- {m['name']} ({m.get('folder') or m['name']}): {m.get('purpose', '')}; API: "
            + "; ".join(str(a) for a in (m.get("public_api") or [])[:8])
            + (f"; bağımlı: {', '.join(map(str, m.get('depends_on') or []))}" if m.get("depends_on") else "")
            for m in modules)
        file_system = (
            "Sen kıdemli bir yazılım mimarısın. Verilen modül sözleşmesindeki TEK BİR MODÜL için dosya planı çıkar. "
            "YALNIZCA şu JSON'u döndür:\n"
            '{"files": [{"path": "app/auth/service.py", "purpose": "...", "estimated_lines": 150, '
            '"depends_on": ["app/db/models.py"], "public_api": ["class AuthService"]}]}\n'
            f"Kurallar: yalnızca bu modülün klasöründeki dosyalar; en fazla {MAX_FILES_PER_MODULE} dosya; modülün public_api "
            "imzalarını karşıla; diğer modüllere bağımlılıkları onların klasör yollarıyla yaz; Python paketleri için __init__.py ekle."
        )
        all_files: List[Dict[str, Any]] = []
        failed: List[str] = []
        for index, module in enumerate([{"name": "_ortak", "folder": "", "purpose": "Kökteki ortak dosyalar: "
                                         + ", ".join(map(str, contract.get("shared_files") or ["README.md"]))}] + modules):
            await self.checkpoint()
            name = str(module["name"])
            user = (f"PROJE: {contract.get('name', self.name)} — {contract.get('summary', '')}\n"
                    f"Dil: {contract.get('language', '')}; giriş noktası: {contract.get('entry_point', '')}\n\n"
                    f"TÜM MODÜLLER:\n{overview}\n\nŞİMDİ PLANLANACAK MODÜL: {name} "
                    f"(klasör: {module.get('folder') or '(kök)'})\nAmaç: {module.get('purpose', '')}\n\n"
                    f"İstek özeti:\n{self.prompt[:6000]}")
            try:
                text, _ = await self.llm_call(file_system, user, max_tokens=4000, temperature=0.2)
                raw = extract_json(text)
                items = raw.get("files") if isinstance(raw, dict) else raw
                if not isinstance(items, list) or not items:
                    raise ValueError("dosya listesi boş")
                all_files.extend([f for f in items if isinstance(f, dict)][:MAX_FILES_PER_MODULE])
                await self.emit("info", f"Modül planı {index}/{len(modules)}: {name} → {len(items)} dosya", None, {})
            except (ValueError, AttributeError) as exc:
                failed.append(name)
                await self.emit("warning", f"{name} modülünün dosya planı çıkarılamadı: {exc}", None, {})
        try:
            plan = normalize_plan({**contract, "files": all_files}, self.name, MAX_HIER_PLAN_FILES)
        except ValueError as exc:
            raise PlanParseError(f"Hiyerarşik plan boş: {exc}") from exc
        total = sum(f["estimated_lines"] for f in plan["files"])
        note = f" ({len(failed)} modül planlanamadı: {', '.join(failed)})" if failed else ""
        await self.emit("plan", f"Hiyerarşik plan hazır: {len(modules)} modül, {len(plan['files'])} dosya, ~{total} satır"
                                f"{note}. Giriş: {plan['entry_point'] or '-'}", None, {"plan": plan})
        return plan

    def _file_system_prompt(self) -> str:
        """Dosya üretimi için sistem istemini döndürür.

        Returns:
            str: Sistem istemi.
        """
        rules = [
            "Sen titiz bir yazılım mühendisisin. İstenen dosyanın içeriğini eksiksiz ve çalışır biçimde yaz.",
            "Yalnızca dosya içeriğini tek bir kod bloğunda ver; açıklama yazma.",
            "Kesinlikle TODO, 'buraya kod gelecek', '// ...' veya özetleme/placeholder bırakma.",
            "Diğer dosyalardaki imzalara (public_api) birebir uy; olmayan modül/ad içe aktarma.",
        ]
        if self.strict:
            rules.append("STRICT MOD: Tüm Python fonksiyonlarında eksiksiz type hint, docstring ve uygun try/except hata yönetimi olmalı.")
        return "\n".join(rules)

    def _plan_overview(self) -> str:
        """Plandaki dosyaların kısa listesini üretir.

        Returns:
            str: Özet.
        """
        lines = [f"Proje: {self.plan.get('name')} — {self.plan.get('summary', '')}",
                 f"Giriş noktası: {self.plan.get('entry_point') or '-'}", "Dosyalar:"]
        for f in self.plan.get("files", []):
            api = "; ".join(f.get("public_api", [])[:8])
            lines.append(f"- {f['path']}: {f['purpose'][:140]}" + (f" | API: {api}" if api else ""))
        return "\n".join(lines)

    def _dependency_context(self, spec: Dict[str, Any], budget_tokens: int) -> str:
        """Bağımlı dosyaların kodunu (sığarsa tam, sığmazsa imza özeti) bütçe dahilinde toplar.

        Args:
            spec: Dosya tanımı.
            budget_tokens: Bağlam için token bütçesi.

        Returns:
            str: Bağlam metni.
        """
        parts: List[str] = []
        used = 0
        try:
            deps = [d for d in spec.get("depends_on", []) if d in self.files]
            for dep in deps:
                content = self.files[dep]
                full = f"### {dep} (tam içerik)\n```\n{content}\n```"
                tokens = count_tokens(full)
                if used + tokens <= budget_tokens * 0.7:
                    parts.append(full)
                    used += tokens
                else:
                    summary = f"### {dep} (imza özeti)\n{signature_summary(dep, content)}"
                    tokens = count_tokens(summary)
                    if used + tokens > budget_tokens:
                        break
                    parts.append(summary)
                    used += tokens
            # Bağımlılık olarak belirtilmemiş ama üretilmiş diğer dosyaların imzaları (kısa)
            for path, content in self.files.items():
                if path in deps or path == spec["path"] or not path.endswith((".py", ".ts", ".tsx", ".js", ".jsx")):
                    continue
                summary = f"### {path} (imza özeti)\n{signature_summary(path, content, 25)}"
                tokens = count_tokens(summary)
                if used + tokens > budget_tokens:
                    break
                parts.append(summary)
                used += tokens
        except Exception as exc:
            logger.error("Dependency context error: %s", exc)
        return "\n\n".join(parts)

    async def generate_all(self) -> None:
        """Plandaki tüm dosyaları sırayla üretir."""
        specs = self.plan["files"]
        for index, spec in enumerate(specs):
            await self.checkpoint()
            await self.emit("file", f"Üretiliyor ({index + 1}/{len(specs)}): {spec['path']}", spec["path"],
                            {"state": "generating"})
            content = await self.produce_file(spec)
            self.write_file(spec["path"], content)
            await self.emit("file", f"Tamamlandı: {spec['path']} ({len(content.splitlines())} satır)", spec["path"],
                            {"state": "done", "lines": len(content.splitlines())})
            await self.update(done_files=index + 1, progress=5 + 75 * (index + 1) / max(1, len(specs)))

    def write_file(self, rel_path: str, content: str) -> None:
        """Dosyayı diske ve belleğe yazar.

        Args:
            rel_path: Göreli yol.
            content: İçerik.
        """
        try:
            target = self.project_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self.files[rel_path] = content
        except OSError as exc:
            logger.error("Could not write file %s: %s", rel_path, exc)
            raise

    async def produce_file(self, spec: Dict[str, Any]) -> str:
        """Bir dosyayı gerekirse token bütçesine göre parçalara bölerek üretir.

        Args:
            spec: Dosya tanımı.

        Returns:
            str: Dosya içeriği.
        """
        output_tokens = max(2000, min(8192, self.budget // 2))
        context_budget = max(1500, self.budget - output_tokens - 2500)
        est_tokens = spec["estimated_lines"] * TOKENS_PER_LINE
        parts = max(1, math.ceil(est_tokens / (output_tokens * 0.85)))
        overview = self._plan_overview()
        if count_tokens(overview) > context_budget // 3:
            overview = overview[: int(context_budget // 3 * 3.6)]
        deps = self._dependency_context(spec, context_budget - count_tokens(overview))
        content = ""
        lines_per_part = math.ceil(spec["estimated_lines"] / parts)
        if parts > 1:
            await self.emit("info", f"{spec['path']} ~{est_tokens} token; {parts} mantıksal parçada üretilecek.",
                            spec["path"], {"parts": parts})
        for part in range(1, parts + 1):
            request = [
                f"Genel plan:\n{overview}",
                f"İlgili bağımlılık kodları:\n{deps or '(yok)'}",
                f"Kullanıcı isteği (özet):\n{self.prompt[:3000]}",
                f"YAZILACAK DOSYA: {spec['path']}\nAmaç: {spec['purpose']}\n"
                f"Sağlaması gereken API: {'; '.join(spec.get('public_api', [])) or '(serbest)'}",
            ]
            if parts > 1:
                request.append(
                    f"Bu dosya {parts} parçada yazılıyor. Şimdi {part}. parçayı yaz "
                    f"(yaklaşık {(part - 1) * lines_per_part + 1}-{part * lines_per_part}. satırlar). "
                    + ("Dosyanın başından başla (importlar dahil)." if part == 1 else
                       "Önceki parçaları TEKRAR ETME; kaldığı yerden devam et.")
                    + (" Bu son parça; dosyayı eksiksiz bitir." if part == parts else
                       " Parçayı mantıksal bir sınırda (fonksiyon/sınıf sonu) bitir."))
                if content:
                    request.append(f"Şu ana kadar yazılanların imza özeti:\n{signature_summary(spec['path'], content)}\n\n"
                                   "Son satırlar:\n```\n" + "\n".join(content.splitlines()[-40:]) + "\n```")
            chunk = await self.generate_with_continuation("\n\n".join(request), spec["path"], output_tokens)
            content = merge_overlap(content, chunk) if content else chunk
        return content

    async def generate_with_continuation(self, user_prompt: str, path: str, max_tokens: int) -> str:
        """Çıktı kesilirse kaldığı yerden en fazla 5 tur devam ettirerek üretir.

        Args:
            user_prompt: Üretim istemi.
            path: Dosya yolu.
            max_tokens: Çağrı başına azami çıktı.

        Returns:
            str: Birleştirilmiş içerik.
        """
        raw, finish = await self.llm_call(self._file_system_prompt(), user_prompt, max_tokens)
        text = strip_code_fences(raw)
        rounds = 0
        while (finish == "length" or looks_truncated(raw if raw.count("```") % 2 else text, path)) and rounds < MAX_CONTINUE_ROUNDS:
            rounds += 1
            await self.emit("info", f"{path} çıktısı kesildi; devam ettiriliyor (tur {rounds}/{MAX_CONTINUE_ROUNDS}).",
                            path, {"round": rounds})
            tail = "\n".join(text.splitlines()[-40:])
            cont_prompt = (f"`{path}` dosyasını yazarken çıktı kesildi. Son satırlar:\n```\n{tail}\n```\n"
                           "TAM OLARAK kaldığın yerden devam et; önceki satırları tekrar yazma, açıklama ekleme. "
                           "Yalnızca devam kodunu tek kod bloğunda ver.")
            raw, finish = await self.llm_call(self._file_system_prompt(), cont_prompt, max_tokens)
            text = merge_overlap(text, strip_code_fences(raw))
        return text

    async def complete_missing(self) -> None:
        """Boş kalan plan dosyalarını ve projede içe aktarılıp hiç üretilmemiş modülleri tamamlar."""
        for spec in self.plan["files"]:
            await self.checkpoint()
            if len(self.files.get(spec["path"], "").strip().splitlines()) < 1:
                await self.emit("warning", f"Eksik dosya tespit edildi, yeniden üretiliyor: {spec['path']}", spec["path"], {})
                self.write_file(spec["path"], await self.produce_file(spec))
        missing: Dict[str, Set[str]] = {}
        for path, content in list(self.files.items()):
            for issue in static_check(path, content, self.files):
                match = re.search(r"Proje içinde '([\w.]+)' modülü yok", issue.message)
                if issue.kind == "import" and match:
                    missing.setdefault(match.group(1), set()).add(path)
        for module, users in list(missing.items())[:10]:
            await self.checkpoint()
            rel = module.replace(".", "/") + ".py"
            if rel in self.files:
                continue
            importers = "\n".join(f"### {u}\n{signature_summary(u, self.files[u], 30)}" for u in users)
            used_names = set()
            for u in users:
                for m in re.finditer(rf"from\s+\.?{re.escape(module)}\s+import\s+([\w, ()\n]+)", self.files[u]):
                    used_names.update(n.strip(" ()\n") for n in m.group(1).split(",") if n.strip(" ()\n"))
            spec = {"path": rel, "purpose": f"Eksik modül. Şu dosyalar tarafından içe aktarılıyor: {', '.join(sorted(users))}. "
                                            f"Sağlaması gereken adlar: {', '.join(sorted(used_names)) or 'kullanıma göre'}.\n{importers}",
                    "estimated_lines": 120, "depends_on": [], "public_api": sorted(used_names)}
            await self.emit("warning", f"İçe aktarılan ama planlanmamış modül oluşturuluyor: {rel}", rel, {})
            self.write_file(rel, await self.produce_file(spec))
            self.plan["files"].append(spec)
        await self.update(total_files=len(self.files), done_files=len(self.files), plan=self.plan)

    # -- doğrulama -----------------------------------------------------------------

    async def validate_project(self) -> None:
        """Tüm dosyaları statik denetler, onarır; Python giriş noktasını sandbox'ta çalıştırır."""
        repairer = Repairer(self.llm, self.emit)
        paths = sorted(self.files)
        fixed = failed = 0
        for i, path in enumerate(paths):
            await self.checkpoint()
            issues = static_check(path, self.files[path], self.files)
            for kind in ("syntax", "import", "todo"):
                subset = [x for x in issues if x.kind == kind]
                if path.endswith(".py") or kind == "todo":
                    label = {"syntax": "ast", "import": "imports", "todo": "todo"}[kind]
                    await self.emit(label, (f"{path}: {len(subset)} bulgu" if subset else f"{path}: temiz"), path,
                                    {"ok": not subset, "issues": [x.to_dict() for x in subset[:20]]})
            blocking = blocking_issues(issues, self.strict)
            if blocking:
                outcome = await repairer.repair(self.project_dir, path, self.files, self.strict,
                                                self._dependency_context({"path": path, "depends_on": []}, 4000))
                if outcome.fixed:
                    fixed += 1
                    await self.emit("info", f"{path} onarıldı ({outcome.rounds} tur).", path, {"actions": outcome.actions})
                else:
                    failed += 1
                    await self.emit("warning", f"{path}: {len(outcome.remaining)} sorun giderilemedi.", path,
                                    {"issues": [x.to_dict() for x in outcome.remaining[:20]]})
            await self.update(progress=80 + 12 * (i + 1) / max(1, len(paths)))
        self.summary.append(f"Statik kontrol: {len(paths)} dosya, {fixed} onarıldı, {failed} sorunlu kaldı")
        await self.sandbox_phase(repairer)

    async def sandbox_phase(self, repairer: Repairer) -> None:
        """Python giriş noktasını çalıştırır; kod hatasında ilgili dosyayı onarır.

        Args:
            repairer: Onarıcı.
        """
        entry = self.plan.get("entry_point") or ""
        if not entry.endswith(".py") or entry not in self.files:
            self.summary.append("Sandbox: Python giriş noktası olmadığı için atlandı")
            await self.emit("sandbox", "Python giriş noktası yok; sandbox atlandı.", None, {"skipped": True})
            return
        loop = asyncio.get_running_loop()
        line_budget = {"n": 0}

        def on_output(stream: str, line: str) -> None:
            """Canlı çıktıyı (ilk 150 satır) olay olarak yayınlar.

            Args:
                stream: stdout | stderr.
                line: Satır.
            """
            if line_budget["n"] >= 150:
                return
            line_budget["n"] += 1
            asyncio.run_coroutine_threadsafe(self.emit(stream, line[:500], entry, {}), loop)

        await self.checkpoint()
        await self.emit("sandbox", f"Sandbox çalıştırılıyor: python {entry}", entry, {"state": "running"})
        result = await run_sandbox(self.project_dir, entry, self.files, on_output=on_output)
        await self.emit("sandbox", f"Sandbox sonucu: {result.classification} — {result.note}", entry, result.to_dict())
        if result.classification == "code_error":
            culprit = entry
            for m in re.finditer(r'File "([^"]+)", line (\d+)', result.stderr):
                try:
                    rel = Path(m.group(1)).resolve().relative_to(self.project_dir.resolve()).as_posix()
                    if rel in self.files:
                        culprit = rel
                except ValueError:
                    continue
            outcome = await repairer.repair(self.project_dir, culprit, self.files, self.strict,
                                            self._dependency_context({"path": culprit, "depends_on": []}, 4000),
                                            sandbox_entry=entry)
            verdict = "düzeltildi" if outcome.fixed else "düzeltilemedi"
            self.summary.append(f"Sandbox: çalışma zamanı hatası {verdict} ({culprit}, {outcome.rounds} tur)")
            await self.emit("sandbox" if outcome.fixed else "warning", f"Çalışma zamanı hatası {verdict}: {culprit}",
                            culprit, {"ok": outcome.fixed})
        elif result.classification == "env_error":
            self.summary.append(f"Sandbox: ortam kaynaklı durum ({result.note}) — kod hatası sayılmadı")
        else:
            self.summary.append(f"Sandbox: {result.note}")

    # -- paketleme ve bildirim ------------------------------------------------------

    async def package(self, status: str) -> Optional[Path]:
        """ZIP ve birleştirilmiş TXT dosyalarını oluşturur.

        Args:
            status: Son durum.

        Returns:
            Optional[Path]: ZIP yolu (dosya yoksa None).
        """
        try:
            if not self.files and not any(self.project_dir.rglob("*")):
                return None
            await self.update(status="packaging", progress=96 if status == "completed" else None)
            merger = ProjectMerger(self.project_dir, self.zip_top or self.name)
            zip_path = await asyncio.to_thread(merger.write_zip, self.run_dir / f"{self.name}.zip")
            await asyncio.to_thread(merger.write_merged_txt, self.run_dir / f"{self.name}_merged.txt")
            await self.update(zip_path=str(zip_path))
            await self.emit("info", f"Paket hazır: {zip_path.name} ({zip_path.stat().st_size / 1024:.1f} KB)", None,
                            {"zip": zip_path.name})
            return zip_path
        except Exception as exc:
            await self.emit("error", f"Paketleme başarısız: {exc}", None, {})
            return None

    async def notify(self, status: str, error: Optional[str], zip_path: Optional[Path]) -> None:
        """E-posta bildirimi açıksa rapor gönderir.

        Args:
            status: Son durum.
            error: Hata mesajı.
            zip_path: ZIP yolu.
        """
        await self.notify_push(status, error)
        if not self.send_email or status == "cancelled":
            await self.update(email_status="skipped")
            return
        try:
            notifier = Notifier(SmtpConfig.from_settings(self.settings))
            message = await notifier.send_report(ProjectReport(
                project_name=self.name, status=status, file_count=len(self.files),
                validation_summary=self.summary, error=error, zip_path=zip_path,
                download_url=f"{get_public_base_url()}/api/agent/runs/{self.run_id}/download?format=zip",
                duration_seconds=time.monotonic() - self.started))
            await self.update(email_status="sent")
            await self.emit("info", message, None, {"email": "sent"})
        except NotifierError as exc:
            await self.update(email_status="failed")
            await self.emit("warning", f"E-posta gönderilemedi: {exc}", None, {"email": "failed"})


    async def notify_push(self, status: str, error: Optional[str]) -> None:
        """ntfy konusu ayarlıysa telefona anlık bildirim gönderir.

        Args:
            status: Son durum.
            error: Hata mesajı.
        """
        topic = str(self.settings.get("ntfy_topic") or "").strip()
        if not topic or status == "cancelled":
            return
        icon = {"completed": "white_check_mark", "failed": "x"}.get(status, "robot")
        text = f"{self.name}: {status} · {len(self.files)} dosya"
        if error:
            text += f"\nHata: {error[:300]}"
        try:
            await send_ntfy(str(self.settings.get("ntfy_server") or "https://ntfy.sh"), topic,
                            f"CodeAgent - {self.name}", text, "high" if status == "failed" else "default", icon)
            await self.emit("info", "Anlık bildirim (ntfy) gönderildi.", None, {"ntfy": "sent"})
        except NotifierError as exc:
            await self.emit("warning", f"ntfy bildirimi gönderilemedi: {exc}", None, {"ntfy": "failed"})


# ---------------------------------------------------------------------------
# Çalıştırma yöneticisi (kalıcılık + canlı yayın)
# ---------------------------------------------------------------------------

class AgentRunManager:
    """Ajan çalıştırmalarını başlatır, durumlarını kalıcı tutar ve SSE abonelerine yayınlar."""

    def __init__(self) -> None:
        """Boş yönetici."""
        self.controls: Dict[int, RunControl] = {}
        self.tasks: Dict[int, asyncio.Task[str]] = {}
        self.subscribers: Dict[int, Set[asyncio.Queue[Dict[str, Any]]]] = {}
        self._emit_locks: Dict[int, asyncio.Lock] = {}
        self.chat_anchor: Dict[int, Tuple[int, int]] = {}

    def subscribe(self, run_id: int) -> asyncio.Queue[Dict[str, Any]]:
        """Canlı olaylar için kuyruk açar.

        Args:
            run_id: Çalıştırma kimliği.

        Returns:
            asyncio.Queue: Olay kuyruğu.
        """
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=5000)
        self.subscribers.setdefault(run_id, set()).add(queue)
        return queue

    def unsubscribe(self, run_id: int, queue: asyncio.Queue[Dict[str, Any]]) -> None:
        """Kuyruğu kapatır.

        Args:
            run_id: Çalıştırma kimliği.
            queue: Kuyruk.
        """
        self.subscribers.get(run_id, set()).discard(queue)

    def _publish(self, run_id: int, event: str, data: Dict[str, Any]) -> None:
        """Abonelere olay gönderir (dolu kuyruklar atlanır).

        Args:
            run_id: Çalıştırma kimliği.
            event: Olay adı.
            data: Veri.
        """
        for queue in list(self.subscribers.get(run_id, set())):
            try:
                queue.put_nowait({"event": event, "data": data})
            except asyncio.QueueFull:
                logger.debug("Subscriber queue full, event dropped")

    def is_active(self, run_id: int) -> bool:
        """Çalıştırma hâlâ sürüyor mu.

        Args:
            run_id: Çalıştırma kimliği.

        Returns:
            bool: Sürüyorsa True.
        """
        task = self.tasks.get(run_id)
        return task is not None and not task.done()

    async def emit(self, run_id: int, kind: str, message: str, file: Optional[str], data: Dict[str, Any]) -> None:
        """Olayı kaydeder ve yayınlar.

        Args:
            run_id: Çalıştırma kimliği.
            kind: Olay türü.
            message: Mesaj.
            file: İlgili dosya.
            data: Ek veri.
        """
        # Kilit FIFO'dur: iş parçacıklarından sırayla planlanan olaylar aynı sırayla kaydedilir.
        lock = self._emit_locks.setdefault(run_id, asyncio.Lock())
        try:
            async with lock:
                async with session_scope() as session:
                    row = AgentEventRow(run_id=run_id, kind=kind, message=message, file=file, data=data or {})
                    session.add(row)
                    await session.flush()
                    payload = agent_event_to_dict(row)
                self._publish(run_id, "event", payload)
        except Exception as exc:
            logger.error("Could not save event: %s", exc)

    async def update(self, run_id: int, **fields: Any) -> None:
        """Çalıştırma alanlarını günceller ve yayınlar (None değerler yok sayılır).

        Args:
            run_id: Çalıştırma kimliği.
            **fields: Güncellenecek alanlar.
        """
        try:
            async with session_scope() as session:
                run = await session.get(AgentRun, run_id)
                if run is None:
                    return
                for key, value in fields.items():
                    if value is not None and hasattr(run, key):
                        setattr(run, key, value)
                payload = agent_run_to_dict(run)
                plan = run.plan
            self._publish(run_id, "run", payload)
            if "plan" in fields and plan:
                self._publish(run_id, "plan", plan)
        except Exception as exc:
            logger.error("Could not update run: %s", exc)

    async def start(self, prompt: str, name: str, chat_id: Optional[int], strict: bool, send_email: bool,
                    base_upload_id: Optional[str] = None) -> Dict[str, Any]:
        """Yeni çalıştırma oluşturup arka planda başlatır.

        `base_upload_id` verilirse yüklenen proje temel alınır ve istek onun üzerine uygulanır
        (güncelleme modu); sohbete istek ve bitişte özet mesajı eklenir.

        Args:
            prompt: Spesifikasyon veya güncelleme isteği.
            name: Proje adı.
            chat_id: İlişkili sohbet.
            strict: Strict mod.
            send_email: Bitince e-posta.
            base_upload_id: Güncellenecek yükleme (opsiyonel).

        Returns:
            Dict[str, Any]: `AgentRun` sözlüğü.
        """
        settings = await get_all_settings()
        mode = "edit" if base_upload_id else "create"
        async with session_scope() as session:
            run = AgentRun(name=slugify(name or prompt[:40]), prompt=prompt, chat_id=chat_id, status="queued",
                           strict_mode=strict, send_email=send_email, mode=mode, base_upload_id=base_upload_id)
            session.add(run)
            await session.flush()
            run.output_dir = str(RUNS_DIR / str(run.id))
            run_id = run.id
            payload = agent_run_to_dict(run)
            if chat_id is not None:
                chat = await session.get(Chat, chat_id)
                if chat is not None:
                    if mode == "edit":
                        from backend.services import upload_store
                        try:
                            label = upload_store.load_meta(base_upload_id or "")["name"]
                        except upload_store.UploadError:
                            label = "proje"
                        content = f"{prompt}\n\n📎 {label} · 🔧 Agentic güncelleme #{run_id}"
                        uploads = [base_upload_id]
                    else:
                        short = prompt.strip()
                        if len(short) > 1500:
                            short = short[:1500].rstrip() + " …"
                        content = f"{short}\n\n🤖 Agentic proje #{run_id}"
                        uploads = []
                    anchor = Message(chat_id=chat_id, parent_id=chat.active_leaf_id, role="user",
                                     content=content, upload_ids=uploads)
                    session.add(anchor)
                    await session.flush()
                    chat.active_leaf_id = anchor.id
                    chat.updated_at = utcnow()
                    if chat.title in ("", "Yeni Sohbet"):
                        chat.title = (prompt.strip().splitlines() or ["Proje güncelleme"])[0][:60]
                    self.chat_anchor[run_id] = (chat_id, anchor.id)
        control = RunControl()
        self.controls[run_id] = control

        async def _emit(kind: str, message: str, file: Optional[str], data: Dict[str, Any]) -> None:
            """Motor için bağlanmış olay yayınlayıcı."""
            await self.emit(run_id, kind, message, file, data)

        async def _update(**fields: Any) -> None:
            """Motor için bağlanmış güncelleyici."""
            await self.update(run_id, **fields)

        engine: LongProjectEngine
        if mode == "edit":
            from backend.project_editor import ProjectEditEngine
            engine = ProjectEditEngine(run_id, prompt, payload["name"], strict, send_email, settings,
                                       make_client(settings), control, _emit, _update, base_upload_id=base_upload_id)
        else:
            engine = LongProjectEngine(run_id, prompt, payload["name"], strict, send_email, settings,
                                       make_client(settings), control, _emit, _update)
        task = asyncio.create_task(self._run(run_id, engine), name=f"agent-run-{run_id}")
        self.tasks[run_id] = task
        return payload

    async def _run(self, run_id: int, engine: LongProjectEngine) -> str:
        """Motoru çalıştırır ve bitişte abonelere `end` gönderir.

        Args:
            run_id: Çalıştırma kimliği.
            engine: Motor.

        Returns:
            str: Son durum.
        """
        status = "failed"
        try:
            status = await engine.run()
        except Exception as exc:
            logger.exception("Run task crashed: %s", exc)
            await self.update(run_id, status="failed", error=str(exc), finished_at=utcnow())
        finally:
            self.controls.pop(run_id, None)
            self._emit_locks.pop(run_id, None)
            await self._post_chat_summary(run_id, engine)
            async with session_scope() as session:
                run = await session.get(AgentRun, run_id)
                final = agent_run_to_dict(run) if run else {"id": run_id, "status": status}
            self._publish(run_id, "end", final)
        return status

    async def _post_chat_summary(self, run_id: int, engine: LongProjectEngine) -> None:
        """Çalıştırma bitince sohbete özet + indirme bağlantısı içeren cevap ekler.

        Args:
            run_id: Çalıştırma kimliği.
            engine: Motor.
        """
        anchor = self.chat_anchor.pop(run_id, None)
        if anchor is None or not hasattr(engine, "chat_summary"):
            return
        chat_id, parent_id = anchor
        try:
            text = engine.chat_summary(run_id)  # type: ignore[attr-defined]
            async with session_scope() as session:
                chat = await session.get(Chat, chat_id)
                if chat is None:
                    return
                msg = Message(chat_id=chat_id, parent_id=parent_id, role="assistant", content=text,
                              model=str(engine.settings.get("model") or ""))
                session.add(msg)
                await session.flush()
                if chat.active_leaf_id == parent_id:
                    chat.active_leaf_id = msg.id
                chat.updated_at = utcnow()
        except Exception as exc:
            logger.error("Could not write summary to chat: %s", exc)

    async def pause(self, run_id: int) -> None:
        """Çalıştırmayı duraklatır.

        Args:
            run_id: Çalıştırma kimliği.
        """
        control = self.controls.get(run_id)
        if control:
            control.pause()

    async def resume(self, run_id: int) -> None:
        """Çalıştırmayı devam ettirir.

        Args:
            run_id: Çalıştırma kimliği.
        """
        control = self.controls.get(run_id)
        if control:
            control.resume()

    async def cancel(self, run_id: int) -> None:
        """Çalıştırmayı iptal eder.

        Args:
            run_id: Çalıştırma kimliği.
        """
        control = self.controls.get(run_id)
        if control:
            control.cancel()

    async def shutdown(self) -> None:
        """Tüm çalıştırmaları iptal eder (uygulama kapanışında)."""
        for control in self.controls.values():
            control.cancel()
        for task in list(self.tasks.values()):
            if not task.done():
                try:
                    await asyncio.wait_for(task, timeout=5)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    task.cancel()

    async def events(self, run_id: int) -> List[Dict[str, Any]]:
        """Kayıtlı tüm olayları döndürür.

        Args:
            run_id: Çalıştırma kimliği.

        Returns:
            List[Dict[str, Any]]: Olaylar.
        """
        async with session_scope() as session:
            rows = (await session.execute(select(AgentEventRow).where(AgentEventRow.run_id == run_id)
                                          .order_by(AgentEventRow.id))).scalars().all()
            return [agent_event_to_dict(r) for r in rows]

    @staticmethod
    def project_dir(run_id: int) -> Path:
        """Çalıştırmanın proje klasörünü döndürür.

        Args:
            run_id: Çalıştırma kimliği.

        Returns:
            Path: Klasör.
        """
        return RUNS_DIR / str(run_id) / "project"

    @staticmethod
    def file_listing(run_id: int, plan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Dosya listesi ve ağaç (plan durumlarıyla) döndürür.

        Args:
            run_id: Çalıştırma kimliği.
            plan: Plan.

        Returns:
            Dict[str, Any]: `{files, tree}`.
        """
        root = RUNS_DIR / str(run_id) / "project"
        files: List[Dict[str, Any]] = []
        sizes: Dict[str, int] = {}
        try:
            existing: Dict[str, Path] = {}
            if root.exists():
                for p in root.rglob("*"):
                    if p.is_file() and "__pycache__" not in p.parts:
                        existing[p.relative_to(root).as_posix()] = p
            planned = [f["path"] for f in (plan or {}).get("files", [])]
            edit_mode = (RUNS_DIR / str(run_id) / "original").exists()
            changes: Dict[str, str] = {}
            if edit_mode:
                from backend.project_editor import run_change_status
                changes = run_change_status(RUNS_DIR / str(run_id))
            planned_actions = {f["path"]: f.get("action") for f in (plan or {}).get("files", [])}
            for rel in dict.fromkeys(planned + sorted(existing) + sorted(p for p, s in changes.items() if s == "deleted")):
                path = existing.get(rel)
                if path is not None:
                    size = path.stat().st_size
                    sizes[rel] = size
                    lines = 0
                    if size <= 5 * 1024 * 1024:
                        data = path.read_bytes()
                        lines = data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)
                    status = changes.get(rel, "done") if edit_mode else "done"
                    if edit_mode and status == "unchanged" and planned_actions.get(rel) in ("modify", "delete"):
                        status = "pending"
                    files.append({"path": rel, "lines": lines, "bytes": size, "status": status})
                elif edit_mode and changes.get(rel) == "deleted":
                    files.append({"path": rel, "lines": 0, "bytes": 0, "status": "deleted"})
                else:
                    files.append({"path": rel, "lines": 0, "bytes": 0, "status": "pending"})
        except Exception as exc:
            logger.error("File list error: %s", exc)
        return {"files": files, "tree": build_tree([f["path"] for f in files], sizes)}

    @staticmethod
    def delete_run_files(run_id: int) -> None:
        """Çalıştırma klasörünü siler.

        Args:
            run_id: Çalıştırma kimliği.
        """
        try:
            shutil.rmtree(RUNS_DIR / str(run_id), ignore_errors=True)
        except Exception as exc:
            logger.warning("Could not delete folder: %s", exc)


RUN_MANAGER = AgentRunManager()
