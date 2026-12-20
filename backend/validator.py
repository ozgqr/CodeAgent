# FILE: backend/validator.py
"""Doğrulama ve otomatik düzeltme modülü.

- Statik kontrol: `ast.parse` sözdizimi, proje içi `from x import y` tutarlılığı, TODO/placeholder taraması
- Sandbox: zaman aşımlı alt süreçte çalıştırma, canlı stdout/stderr, ortam/kod hatası ayrımı
- Yama onarımı: SEARCH/REPLACE blokları (girinti toleranslı), bozulursa geri alma veya küçük
  dosyayı baştan yazdırma; aynı hata imzasında ya da en fazla 4 turda durma.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from backend.llm_client import LLMClient, LLMError

logger = logging.getLogger("ai_studio.validator")

MAX_FIX_ROUNDS: int = 4
SANDBOX_TIMEOUT: float = 15.0
FULL_REWRITE_MAX_LINES: int = 250

EmitFn = Callable[[str, str, Optional[str], Dict[str, Any]], Awaitable[None]]


@dataclass
class Issue:
    """Tek bir doğrulama bulgusu."""

    kind: str  # syntax | import | todo | runtime
    file: str
    message: str
    line: Optional[int] = None
    severity: str = "error"  # error | warning

    def to_dict(self) -> Dict[str, Any]:
        """Sözlüğe çevirir.

        Returns:
            Dict[str, Any]: Alanlar.
        """
        return asdict(self)


@dataclass
class SandboxResult:
    """Sandbox çalıştırma sonucu."""

    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool
    classification: str  # ok | timeout_ok | env_error | code_error
    duration: float = 0.0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Sözlüğe çevirir (çıktılar kısaltılır).

        Returns:
            Dict[str, Any]: Alanlar.
        """
        data = asdict(self)
        data["stdout"] = self.stdout[-4000:]
        data["stderr"] = self.stderr[-4000:]
        return data


@dataclass
class FixOutcome:
    """Bir dosyanın onarım döngüsü sonucu."""

    file: str
    fixed: bool
    rounds: int
    remaining: List[Issue] = field(default_factory=list)
    actions: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Statik kontrol
# ---------------------------------------------------------------------------

_TODO_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"(#|//|/\*|<!--)\s*(TODO|FIXME|XXX)\b", re.IGNORECASE), "TODO/FIXME işareti"),
    (re.compile(r"buraya\s+(kod|.*gelecek)", re.IGNORECASE), "placeholder ('buraya ... gelecek')"),
    (re.compile(r"^\s*(#|//)\s*\.\.\.\s*$"), "yorum içinde '...' (kesilmiş kod)"),
    (re.compile(r"(#|//)\s*(rest of|remaining|geri kalan|kalan kod|implementation here|your code here|"
                r"implement (this|me)|add (your|more) code)", re.IGNORECASE), "özetlenmiş/eksik kod"),
    (re.compile(r"(#|//)\s*\.\.\.\s*(existing|önceki|mevcut|same as)", re.IGNORECASE), "kısaltılmış kod"),
]


def scan_placeholders(rel_path: str, content: str) -> List[Issue]:
    """TODO ve placeholder kalıplarını tarar.

    Args:
        rel_path: Proje içi göreli yol.
        content: Dosya içeriği.

    Returns:
        List[Issue]: Bulgular (severity=warning; strict modda hata sayılır).
    """
    issues: List[Issue] = []
    try:
        for lineno, line in enumerate(content.splitlines(), start=1):
            for pattern, label in _TODO_PATTERNS:
                if pattern.search(line):
                    issues.append(Issue("todo", rel_path, f"{label}: {line.strip()[:120]}", lineno, "warning"))
                    break
        if rel_path.endswith(".py"):
            try:
                tree = ast.parse(content)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(getattr(b, "value", None), ast.Constant) and isinstance(b.value.value, str))]
                        if len(body) == 1 and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and body[0].value.value is Ellipsis:
                            decorators = {getattr(d, "id", getattr(d, "attr", "")) for d in node.decorator_list}
                            if not decorators & {"abstractmethod", "overload"}:
                                issues.append(Issue("todo", rel_path, f"'{node.name}' gövdesi yalnızca '...'", node.lineno, "warning"))
                        if len(body) == 1 and isinstance(body[0], ast.Raise):
                            exc = body[0].exc
                            name = getattr(getattr(exc, "func", exc), "id", "")
                            decorators = {getattr(d, "id", getattr(d, "attr", "")) for d in node.decorator_list}
                            if name == "NotImplementedError" and "abstractmethod" not in decorators:
                                issues.append(Issue("todo", rel_path, f"'{node.name}' uygulanmamış (NotImplementedError)", node.lineno, "warning"))
            except SyntaxError:
                pass
    except Exception as exc:
        logger.error("Placeholder scan error: %s", exc)
    return issues


def check_syntax(rel_path: str, content: str) -> List[Issue]:
    """Python sözdizimini `ast.parse` ile denetler.

    Args:
        rel_path: Göreli yol.
        content: İçerik.

    Returns:
        List[Issue]: Sözdizimi hatası varsa tek elemanlı liste.
    """
    try:
        ast.parse(content, filename=rel_path)
        return []
    except SyntaxError as exc:
        return [Issue("syntax", rel_path, f"{exc.msg} → {(exc.text or '').strip()[:120]}", exc.lineno)]
    except ValueError as exc:
        return [Issue("syntax", rel_path, f"Ayrıştırılamadı: {exc}")]


def _module_index(files: Dict[str, str]) -> Dict[str, str]:
    """Python dosyalarını noktalı modül adlarına eşler.

    Hem proje kökünden hem de her üst `src`-benzeri klasörden erişilebilen adlar eklenir.

    Args:
        files: göreli_yol -> içerik.

    Returns:
        Dict[str, str]: modül_adı -> göreli_yol.
    """
    index: Dict[str, str] = {}
    try:
        for rel in files:
            if not rel.endswith(".py"):
                continue
            parts = Path(rel).with_suffix("").parts
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
            for start in range(len(parts)):
                name = ".".join(parts[start:])
                if name and name not in index:
                    index[name] = rel
    except Exception as exc:
        logger.error("Module index error: %s", exc)
    return index


def _top_level_names(content: str) -> Optional[Set[str]]:
    """Modülün üst düzeyde tanımladığı adları döndürür.

    Args:
        content: Modül kaynağı.

    Returns:
        Optional[Set[str]]: Adlar; `__getattr__` veya yıldızlı import varsa None (denetlenemez).
    """
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return None
    names: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if node.name == "__getattr__":
                return None
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    return None
                names.add(alias.asname or alias.name)
        elif isinstance(node, (ast.If, ast.Try)):
            for sub in ast.walk(node):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(sub.name)
                elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    names.add(sub.id)
                elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for alias in sub.names:
                        names.add((alias.asname or alias.name).split(".")[0])
    return names


def check_imports(rel_path: str, content: str, files: Dict[str, str]) -> List[Issue]:
    """Proje içi importların gerçekten var olan modül ve adlara işaret ettiğini doğrular.

    Üçüncü parti/stdlib modüller denetlenmez (sandbox'ta ortam hatası olarak ayrılır).

    Args:
        rel_path: Denetlenen dosya.
        content: İçeriği.
        files: Projedeki tüm dosyalar.

    Returns:
        List[Issue]: Tutarsızlıklar.
    """
    issues: List[Issue] = []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return issues
    index = _module_index(files)
    project_roots = {name.split(".")[0] for name in index}
    current_pkg = list(Path(rel_path).parent.parts)
    try:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    base = current_pkg[: len(current_pkg) - (node.level - 1)] if node.level - 1 <= len(current_pkg) else []
                    module = ".".join([*base, *(node.module.split(".") if node.module else [])])
                else:
                    module = node.module or ""
                if not module:
                    continue
                top = module.split(".")[0]
                target = index.get(module)
                if target is None:
                    if node.level or (top in project_roots and top not in sys.stdlib_module_names):
                        # Alt modül olarak içe aktarılan adlar (from pkg import sub) geçerlidir.
                        if all(index.get(f"{module}.{a.name}") for a in node.names if a.name != "*"):
                            continue
                        issues.append(Issue("import", rel_path, f"Proje içinde '{module}' modülü yok", node.lineno))
                    continue
                names = _top_level_names(files.get(target, ""))
                if names is None:
                    continue
                for alias in node.names:
                    if alias.name == "*" or alias.name in names or index.get(f"{module}.{alias.name}"):
                        continue
                    issues.append(Issue("import", rel_path,
                                        f"'{module}' modülünde '{alias.name}' tanımlı değil ({target})", node.lineno))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in project_roots and top not in sys.stdlib_module_names and alias.name not in index:
                        issues.append(Issue("import", rel_path, f"Proje içinde '{alias.name}' modülü yok", node.lineno))
    except Exception as exc:
        logger.error("Import check error (%s): %s", rel_path, exc)
    return issues


_NODE_PATH: Optional[str] = None
_NODE_CHECKED = False
_JS_CACHE: Dict[str, List[Tuple[Optional[int], str]]] = {}
_JSX_HINT = re.compile(r"(return\s*\(?\s*<[A-Za-z]|<[A-Z]\w*[\s/>]|</[A-Za-z]\w*>|\brender\s*\(\s*<)")


def _node_binary() -> Optional[str]:
    """Node.js çalıştırılabilir dosyasını (bir kez) bulur."""
    global _NODE_PATH, _NODE_CHECKED
    if not _NODE_CHECKED:
        import shutil

        _NODE_PATH = shutil.which("node")
        _NODE_CHECKED = True
    return _NODE_PATH


def check_js_syntax(rel_path: str, content: str) -> List[Issue]:
    """Düz JavaScript dosyalarını `node --check` ile sözdizimi açısından denetler.

    TypeScript/JSX dosyaları ve JSX içeren .js dosyaları Node ile denetlenemediği için atlanır (yanlış alarm olmasın).
    `import`/`export` içeren dosyalar ES modülü (.mjs) olarak denetlenir. Node yoksa sessizce atlanır.

    Args:
        rel_path: Göreli yol.
        content: İçerik.

    Returns:
        List[Issue]: Sözdizimi hataları.
    """
    lower = rel_path.lower()
    if not lower.endswith((".js", ".mjs", ".cjs")) or _JSX_HINT.search(content):
        return []
    node = _node_binary()
    if not node:
        return []
    is_esm = lower.endswith(".mjs") or (not lower.endswith(".cjs")
                                        and re.search(r"^\s*(import\s[^(]|export\s)", content, re.MULTILINE))
    key = hashlib.sha1((("m" if is_esm else "c") + content).encode("utf-8", "replace")).hexdigest()
    if key not in _JS_CACHE:
        import tempfile

        found: List[Tuple[Optional[int], str]] = []
        with tempfile.TemporaryDirectory(prefix="jscheck_") as tmp:
            target = Path(tmp) / ("check.mjs" if is_esm else "check.cjs")
            target.write_text(content, encoding="utf-8")
            try:
                proc = subprocess.run([node, "--check", str(target)], capture_output=True, text=True, timeout=15,
                                      encoding="utf-8", errors="replace")
                if proc.returncode != 0:
                    err = proc.stderr or ""
                    line_match = re.search(r"check\.[mc]js:(\d+)", err)
                    msg_match = re.search(r"^(SyntaxError: .+)$", err, re.MULTILINE)
                    if msg_match:
                        found.append((int(line_match.group(1)) if line_match else None, msg_match.group(1)[:300]))
            except (subprocess.TimeoutExpired, OSError) as exc:
                logger.debug("Could not run node --check (%s): %s", rel_path, exc)
        _JS_CACHE[key] = found
    return [Issue("syntax", rel_path, msg, line, "error") for line, msg in _JS_CACHE[key]]


def static_check(rel_path: str, content: str, files: Dict[str, str]) -> List[Issue]:
    """Bir dosyaya tüm statik denetimleri uygular.

    Args:
        rel_path: Göreli yol.
        content: İçerik.
        files: Projedeki tüm dosyalar.

    Returns:
        List[Issue]: Bulgular.
    """
    try:
        issues: List[Issue] = []
        if rel_path.endswith(".py"):
            issues.extend(check_syntax(rel_path, content))
            if not issues:
                issues.extend(check_imports(rel_path, content, files))
        elif rel_path.lower().endswith((".js", ".mjs", ".cjs")):
            issues.extend(check_js_syntax(rel_path, content))
        issues.extend(scan_placeholders(rel_path, content))
        return issues
    except Exception as exc:
        logger.error("Static check error: %s", exc)
        return [Issue("syntax", rel_path, f"Denetlenemedi: {exc}", None, "warning")]


def blocking_issues(issues: List[Issue], strict: bool) -> List[Issue]:
    """Düzeltilmesi gereken bulguları seçer (strict modda uyarılar da hatadır).

    Args:
        issues: Tüm bulgular.
        strict: Strict mod.

    Returns:
        List[Issue]: Engelleyici bulgular.
    """
    return [i for i in issues if i.severity == "error" or strict]


# ---------------------------------------------------------------------------
# Sandbox
# ---------------------------------------------------------------------------

_ENV_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"EOFError"), "Program kullanıcı girdisi (input) bekliyor"),
    (re.compile(r"(TclError|no display name|couldn't connect to display|cannot connect to X server|"
                r"qt\.qpa\.xcb|Could not load the Qt platform plugin)", re.IGNORECASE), "Grafik ekran (GUI) gerektiriyor"),
    (re.compile(r"(Address already in use|Errno 98|Errno 10048)"), "Port zaten kullanımda"),
    (re.compile(r"(ConnectionRefusedError|could not connect to server|Name or service not known|getaddrinfo failed)"),
     "Dış servis/ağ erişimi yok"),
    (re.compile(r"(No such file or directory: '.*\.(env|db|sqlite|csv|json)')"), "Çalışma zamanı veri dosyası eksik"),
]


def classify_error(stderr: str, returncode: Optional[int], timed_out: bool, files: Dict[str, str]) -> Tuple[str, str]:
    """Çalıştırma sonucunu ok / timeout_ok / env_error / code_error olarak sınıflar.

    Args:
        stderr: Hata çıktısı.
        returncode: Çıkış kodu.
        timed_out: Zaman aşımı oldu mu.
        files: Proje dosyaları (eksik modülün projeye ait olup olmadığını anlamak için).

    Returns:
        Tuple[str, str]: (sınıf, açıklama).
    """
    try:
        has_traceback = "Traceback (most recent call last)" in stderr
        if timed_out and not has_traceback:
            return "timeout_ok", "Program zaman aşımına kadar hatasız çalıştı (sunucu/uzun süreli süreç olabilir)."
        if returncode == 0 and not has_traceback:
            return "ok", "Program başarıyla tamamlandı."
        missing = re.search(r"ModuleNotFoundError: No module named '([^']+)'", stderr)
        if missing:
            module = missing.group(1)
            index = _module_index(files)
            if module in index or module.split(".")[0] in {n.split(".")[0] for n in index}:
                return "code_error", f"Proje içi modül çözümlenemedi: {module}"
            return "env_error", f"Bağımlılık kurulu değil: {module} (requirements ile kurulmalı)"
        for pattern, label in _ENV_PATTERNS:
            if pattern.search(stderr):
                return "env_error", label
        return "code_error", "Program hata ile sonlandı."
    except Exception as exc:
        logger.error("Classification error: %s", exc)
        return "code_error", str(exc)


async def run_sandbox(project_dir: Path, entry: str, files: Dict[str, str], timeout: float = SANDBOX_TIMEOUT,
                      on_output: Optional[Callable[[str, str], None]] = None) -> SandboxResult:
    """Giriş noktasını korumalı bir alt süreçte zaman aşımıyla çalıştırır.

    Süreç ayrı bir süreç grubunda, stdin kapalı, `PYTHONPATH` proje köküne ayarlı ve
    kısıtlı ortam değişkenleriyle başlatılır; zaman aşımında süreç ağacı öldürülür.

    Args:
        project_dir: Proje klasörü (cwd).
        entry: Göreli giriş dosyası (.py).
        files: Proje dosyaları (sınıflandırma için).
        timeout: Saniye.
        on_output: `(stream, line)` canlı çıktı geri çağrısı (iş parçacığından çağrılır).

    Returns:
        SandboxResult: Sonuç.
    """
    started = time.monotonic()
    if not entry.endswith(".py") or not (project_dir / entry).is_file():
        return SandboxResult(None, "", "", False, "ok", 0.0, "Python giriş noktası yok; sandbox atlandı.")

    def _run() -> SandboxResult:
        """Alt süreci eşzamanlı olarak çalıştırır.

        Returns:
            SandboxResult: Sonuç.
        """
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL", "COMSPEC", "PATHEXT",
            "APPDATA", "LOCALAPPDATA", "VIRTUAL_ENV"}}
        env.update({"PYTHONPATH": str(project_dir), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                    "PYTHONDONTWRITEBYTECODE": "1", "AI_STUDIO_SANDBOX": "1", "MPLBACKEND": "Agg"})
        kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        out_lines: List[str] = []
        err_lines: List[str] = []
        try:
            proc = subprocess.Popen([sys.executable, "-u", entry], cwd=str(project_dir), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **kwargs)
        except OSError as exc:
            return SandboxResult(None, "", str(exc), False, "env_error", 0.0, f"Süreç başlatılamadı: {exc}")

        def _pump(stream: Any, sink: List[str], name: str) -> None:
            """Akışı satır satır okuyup biriktirir.

            Args:
                stream: Okunacak boru.
                sink: Hedef liste.
                name: stdout | stderr.
            """
            try:
                for raw in iter(stream.readline, b""):
                    text = raw.decode("utf-8", "replace").rstrip("\n")
                    if sum(len(s) for s in sink) < 200_000:
                        sink.append(text)
                    if on_output:
                        try:
                            on_output(name, text)
                        except Exception:
                            pass
            except (OSError, ValueError):
                pass

        threads = [threading.Thread(target=_pump, args=(proc.stdout, out_lines, "stdout"), daemon=True),
                   threading.Thread(target=_pump, args=(proc.stderr, err_lines, "stderr"), daemon=True)]
        for t in threads:
            t.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
        for t in threads:
            t.join(timeout=2)
        stdout, stderr = "\n".join(out_lines), "\n".join(err_lines)
        cls, note = classify_error(stderr, proc.returncode, timed_out, files)
        return SandboxResult(proc.returncode, stdout, stderr, timed_out, cls, time.monotonic() - started, note)

    try:
        return await asyncio.to_thread(_run)
    except Exception as exc:
        logger.exception("Sandbox error: %s", exc)
        return SandboxResult(None, "", str(exc), False, "env_error", time.monotonic() - started, str(exc))


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Süreç ağacını zorla sonlandırır.

    Args:
        proc: Süreç.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            import signal
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
        proc.wait(timeout=5)
    except Exception as exc:
        logger.debug("Could not kill process: %s", exc)


# ---------------------------------------------------------------------------
# SEARCH/REPLACE yama
# ---------------------------------------------------------------------------

_BLOCK_RE = re.compile(r"<{5,9} ?SEARCH[^\n]*\n(.*?)\n?={5,9}[^\n]*\n(.*?)\n?>{5,9} ?REPLACE", re.DOTALL)


def parse_search_replace(text: str) -> List[Tuple[str, str]]:
    """Model çıktısındaki SEARCH/REPLACE bloklarını ayrıştırır.

    Args:
        text: Model çıktısı.

    Returns:
        List[Tuple[str, str]]: (aranan, yerine konan) çiftleri.
    """
    try:
        return [(m.group(1), m.group(2)) for m in _BLOCK_RE.finditer(text)]
    except Exception as exc:
        logger.error("Patch parse error: %s", exc)
        return []


def _indent_of(line: str) -> str:
    """Satırın baştaki boşluğunu döndürür.

    Args:
        line: Satır.

    Returns:
        str: Girinti.
    """
    return line[: len(line) - len(line.lstrip())]


def apply_search_replace(content: str, search: str, replace: str) -> Optional[str]:
    """Tek bir SEARCH/REPLACE bloğunu uygular.

    Önce birebir eşleşme denenir; olmazsa satırlar boşluklardan arındırılarak aranır ve
    yerine konan blok, bulunan konumun girintisine göre yeniden girintilenir.

    Args:
        content: Dosya içeriği.
        search: Aranan metin.
        replace: Yeni metin.

    Returns:
        Optional[str]: Yeni içerik veya eşleşme yoksa None.
    """
    try:
        if search and search in content:
            return content.replace(search, replace, 1)
        lines = content.splitlines()
        s_lines = [l for l in search.splitlines()]
        while s_lines and not s_lines[0].strip():
            s_lines.pop(0)
        while s_lines and not s_lines[-1].strip():
            s_lines.pop()
        if not s_lines:
            return None
        stripped = [l.strip() for l in s_lines]
        n = len(stripped)
        for i in range(len(lines) - n + 1):
            if all(lines[i + j].strip() == stripped[j] for j in range(n)):
                found_indent = _indent_of(lines[i])
                search_indent = _indent_of(s_lines[0])
                new_lines: List[str] = []
                for r in replace.splitlines():
                    if not r.strip():
                        new_lines.append("")
                    elif r.startswith(search_indent):
                        new_lines.append(found_indent + r[len(search_indent):])
                    else:
                        new_lines.append(found_indent + r.lstrip())
                result = lines[:i] + new_lines + lines[i + n:]
                return "\n".join(result) + ("\n" if content.endswith("\n") else "")
        return None
    except Exception as exc:
        logger.error("Patch apply error: %s", exc)
        return None


def strip_code_fences(text: str) -> str:
    """Model çıktısındaki ``` çitlerini ve `FILE:` başlıklarını temizler.

    Args:
        text: Model çıktısı.

    Returns:
        str: Ham kod.
    """
    try:
        lines = text.strip("\n").splitlines()
        # Araç/etiket sarmalayıcıları (<write path>, </write>, <file ...>) ve FILE: başlıkları
        while lines and (re.match(r"^\s*(#|//)?\s*FILE:\s*\S+", lines[0])
                         or re.match(r"^\s*</?(write|file|create|content)\b[^>]*>\s*\S*\s*$", lines[0], re.I)):
            lines.pop(0)
        while lines and re.match(r"^\s*</(write|file|create|content)>\s*$", lines[-1], re.I):
            lines.pop()
        # Yalnızca dosya yolundan ibaret ilk yorum satırı (ör. "# proje/SECURITY.md")
        if lines and re.match(r"^\s*(#|//|<!--)\s*[\w.\-]+(/[\w.\-]+)+\.\w+\s*(-->)?\s*$", lines[0]):
            lines.pop(0)
            while lines and not lines[0].strip():
                lines.pop(0)
        if lines and lines[0].strip().startswith("```"):
            lines.pop(0)
            for idx in range(len(lines) - 1, -1, -1):
                if lines[idx].strip().startswith("```"):
                    lines = lines[:idx]
                    break
        elif lines and lines[-1].strip() == "```":
            lines.pop()
        return "\n".join(lines).rstrip() + "\n"
    except Exception as exc:
        logger.error("Fence stripping error: %s", exc)
        return text


def error_signature(issues: List[Issue], sandbox: Optional[SandboxResult]) -> str:
    """Döngü tespiti için hata imzası üretir.

    Args:
        issues: Bulgular.
        sandbox: Sandbox sonucu.

    Returns:
        str: Kısa özet karması.
    """
    try:
        parts = sorted(f"{i.kind}:{i.line}:{i.message[:80]}" for i in issues)
        if sandbox and sandbox.classification == "code_error":
            tail = [l for l in sandbox.stderr.splitlines() if l.strip()][-1:]
            parts.append("rt:" + "".join(tail)[:160])
        return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
    except Exception:
        return str(time.time())


class Repairer:
    """LLM destekli dosya onarım döngüsü."""

    def __init__(self, llm: LLMClient, emit: EmitFn, max_rounds: int = MAX_FIX_ROUNDS) -> None:
        """Onarıcıyı yapılandırır.

        Args:
            llm: LLM istemcisi.
            emit: `(kind, message, file, data)` olay geri çağrısı.
            max_rounds: Azami tur sayısı.
        """
        self.llm = llm
        self.emit = emit
        self.max_rounds = max_rounds

    async def _ask_patch(self, rel_path: str, content: str, problems: str, context: str) -> str:
        """Modelden SEARCH/REPLACE yaması ister.

        Args:
            rel_path: Dosya yolu.
            content: Mevcut içerik.
            problems: Hata açıklamaları.
            context: İlgili diğer dosyaların imza özetleri.

        Returns:
            str: Model çıktısı.
        """
        numbered = "\n".join(f"{i + 1:4d}| {l}" for i, l in enumerate(content.splitlines()))
        prompt = (
            f"`{rel_path}` dosyasında şu hatalar var:\n{problems}\n\n"
            f"İlgili proje bağlamı:\n{context or '(yok)'}\n\n"
            f"Dosya (satır numaraları yalnızca referans içindir, yamaya yazma):\n{numbered}\n\n"
            "Hataları düzelten en küçük değişiklikleri yalnızca şu biçimde ver:\n"
            "<<<<<<< SEARCH\n(dosyadaki mevcut satırlar, birebir)\n=======\n(yeni satırlar)\n>>>>>>> REPLACE\n"
            "Birden fazla blok kullanabilirsin. Açıklama yazma. Placeholder veya TODO bırakma."
        )
        result = await self.llm.complete([
            {"role": "system", "content": "Sen hassas bir kod onarım uzmanısın. Yalnızca SEARCH/REPLACE blokları üretirsin."},
            {"role": "user", "content": prompt}], temperature=0.1, max_tokens=4096)
        return result.content

    async def _ask_rewrite(self, rel_path: str, content: str, problems: str, context: str) -> str:
        """Küçük dosyayı baştan yazdırır.

        Args:
            rel_path: Dosya yolu.
            content: Mevcut içerik.
            problems: Hata açıklamaları.
            context: Proje bağlamı.

        Returns:
            str: Yeni dosya içeriği.
        """
        prompt = (f"`{rel_path}` dosyasını aşağıdaki hataları gidererek EKSİKSİZ yeniden yaz.\nHatalar:\n{problems}\n\n"
                  f"Proje bağlamı:\n{context or '(yok)'}\n\nMevcut içerik:\n```\n{content}\n```\n"
                  "Yalnızca dosyanın tam içeriğini tek bir kod bloğu olarak döndür; TODO/placeholder bırakma.")
        result = await self.llm.complete([
            {"role": "system", "content": "Sen titiz bir yazılım mühendisisin. Çalışır, eksiksiz kod yazarsın."},
            {"role": "user", "content": prompt}], temperature=0.15, max_tokens=8192)
        return strip_code_fences(result.content)

    async def repair(self, project_dir: Path, rel_path: str, files: Dict[str, str], strict: bool,
                     context: str = "", sandbox_entry: Optional[str] = None) -> FixOutcome:
        """Dosyayı statik/sandbox hataları kalmayana kadar (en fazla 4 tur) onarır.

        Args:
            project_dir: Proje klasörü.
            rel_path: Onarılacak dosya.
            files: Projedeki tüm dosyalar (yerinde güncellenir).
            strict: Strict mod.
            context: Diğer dosyaların imza özetleri.
            sandbox_entry: Verilirse her turda bu giriş noktası da çalıştırılır.

        Returns:
            FixOutcome: Sonuç.
        """
        outcome = FixOutcome(file=rel_path, fixed=False, rounds=0)
        seen: Set[str] = set()
        for round_no in range(1, self.max_rounds + 1):
            content = files.get(rel_path, "")
            issues = blocking_issues(static_check(rel_path, content, files), strict)
            sandbox: Optional[SandboxResult] = None
            if not issues and sandbox_entry:
                sandbox = await run_sandbox(project_dir, sandbox_entry, files)
                if sandbox.classification == "code_error":
                    issues = [Issue("runtime", rel_path, sandbox.stderr[-1500:] or sandbox.note)]
            if not issues:
                outcome.fixed = True
                outcome.remaining = []
                return outcome
            signature = error_signature(issues, sandbox)
            if signature in seen:
                await self.emit("warning", f"Aynı hata tekrarlandı, döngü durduruldu ({rel_path}).", rel_path,
                                {"signature": signature})
                outcome.remaining = issues
                return outcome
            seen.add(signature)
            outcome.rounds = round_no
            problems = "\n".join(f"- [{i.kind}] satır {i.line or '?'}: {i.message}" for i in issues)
            try:
                applied = await self._try_patch(project_dir, rel_path, content, problems, context, files, outcome)
                if not applied and len(content.splitlines()) <= FULL_REWRITE_MAX_LINES:
                    new_content = await self._ask_rewrite(rel_path, content, problems, context)
                    if not check_syntax(rel_path, new_content) or not rel_path.endswith(".py"):
                        files[rel_path] = new_content
                        (project_dir / rel_path).write_text(new_content, encoding="utf-8")
                        outcome.actions.append(f"tur {round_no}: baştan yazıldı")
                        await self.emit("rewrite", f"{rel_path} baştan yazıldı (tur {round_no}).", rel_path, {})
                    else:
                        await self.emit("warning", f"Yeniden yazım da sözdizimi hatası içeriyor ({rel_path}).", rel_path, {})
            except LLMError as exc:
                await self.emit("error", f"Onarım için LLM çağrısı başarısız: {exc}", rel_path, {})
                outcome.remaining = issues
                return outcome
        final = blocking_issues(static_check(rel_path, files.get(rel_path, ""), files), strict)
        outcome.fixed = not final
        outcome.remaining = final
        return outcome

    async def _try_patch(self, project_dir: Path, rel_path: str, content: str, problems: str, context: str,
                         files: Dict[str, str], outcome: FixOutcome) -> bool:
        """Yama ister, uygular; sözdizimini bozarsa geri alır.

        Args:
            project_dir: Proje klasörü.
            rel_path: Dosya.
            content: Mevcut içerik.
            problems: Hata listesi.
            context: Bağlam.
            files: Proje dosyaları (yerinde güncellenir).
            outcome: Eylem günlüğü.

        Returns:
            bool: Yama uygulandıysa True.
        """
        reply = await self._ask_patch(rel_path, content, problems, context)
        blocks = parse_search_replace(reply)
        if not blocks:
            await self.emit("patch", f"Model geçerli SEARCH/REPLACE bloğu üretmedi ({rel_path}).", rel_path, {"ok": False})
            return False
        new_content = content
        applied = 0
        for search, replace in blocks:
            patched = apply_search_replace(new_content, search, replace)
            if patched is not None:
                new_content = patched
                applied += 1
        if applied == 0:
            await self.emit("patch", f"Yama blokları dosyayla eşleşmedi ({rel_path}).", rel_path,
                            {"ok": False, "blocks": len(blocks)})
            return False
        if rel_path.endswith(".py") and check_syntax(rel_path, new_content):
            await self.emit("patch", f"Yama sözdizimini bozdu, geri alındı ({rel_path}).", rel_path, {"ok": False, "reverted": True})
            return False
        files[rel_path] = new_content
        (project_dir / rel_path).write_text(new_content, encoding="utf-8")
        outcome.actions.append(f"{applied}/{len(blocks)} yama bloğu uygulandı")
        await self.emit("patch", f"{applied}/{len(blocks)} yama bloğu uygulandı ({rel_path}).", rel_path,
                        {"ok": True, "applied": applied, "blocks": len(blocks)})
        return True
