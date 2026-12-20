# FILE: backend/services/github_ops.py
"""GitHub hazır işlemleri (deterministik iş akışları).

Model "bu projeyi GitHub'a yükle" gibi istekleri, MCP'nin 26 düşük seviyeli aracını sırayla deneyerek çözmeye
çalışmaz; bunun yerine bu modüldeki hazır işlemleri tek bir araç çağrısıyla kullanır. Her işlem GitHub REST API
ile adım adım ve doğrulanarak yürütülür:

    push_project   → depo yoksa oluştur → (boşsa ilk commit) → dosyaları blob olarak yükle → ağaç → commit → dal
    create_repo    → depo oluştur
    list_repos     → depolarımı listele
    create_issue   → issue aç
    search_repos   → herkese açık depolarda ara
    get_file       → depodan dosya oku
    delete_repo    → (yalnızca kullanıcı açıkça isterse) depoyu sil

Kaynaklar (yüklenecek proje):
    upload:<id>  → sohbete eklenen ZIP / dosya
    run:<id>     → ajanın ürettiği / güncellediği proje
    app          → CodeAgent uygulamasının kendi klasörü (.venv, node_modules, veriler ve gizli dosyalar hariç)

Güvenlik: `.env`, veritabanı, anahtar/sertifika dosyaları, `secrets*` ve büyük ikili dosyalar asla yüklenmez.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

from backend.services.security_guard import is_sensitive_filename

logger = logging.getLogger("ai_studio.github_ops")

API = os.getenv("GITHUB_API_URL", "https://api.github.com").rstrip("/")  # GitHub Enterprise için değiştirilebilir
APP_ROOT = Path(__file__).resolve().parent.parent.parent
MAX_FILE_BYTES = 50 * 1024 * 1024          # GitHub 100 MB'ı reddeder; 50 MB üstünü uyarıyla atlıyoruz
MAX_FILES = 5000
MAX_TOTAL_BYTES = 500 * 1024 * 1024
BLOB_CONCURRENCY = 6
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
             ".ruff_cache", ".idea", ".vscode", "dist", "build", ".next", ".turbo", "_degisiklikler"}
APP_SKIP_DIRS = SKIP_DIRS | {"data", "workspace", "runs", "uploads"}
SKIP_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
SKIP_SUFFIXES = (".pyc", ".pyo", ".log", ".tsbuildinfo", ".db-journal", ".bak")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

ProgressFn = Optional[Callable[[str], Awaitable[None]]]


class GitHubOpError(Exception):
    """Kullanıcıya gösterilebilir GitHub işlem hatası."""


@dataclass
class PushResult:
    """Yükleme sonucu."""

    repo: str
    url: str
    branch: str
    commit: str
    uploaded: int
    skipped: List[str] = field(default_factory=list)
    created_repo: bool = False
    mode: str = "merge"
    removed: List[str] = field(default_factory=list)
    kept: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """JSON'a dönüştürülebilir özet."""
        return {"repo": self.repo, "url": self.url, "branch": self.branch, "commit": self.commit,
                "uploaded_files": self.uploaded, "skipped": self.skipped[:50], "skipped_count": len(self.skipped),
                "created_repo": self.created_repo, "mode": self.mode, "removed": self.removed[:100],
                "removed_count": len(self.removed), "kept_count": self.kept}


PUSH_MODES = ("merge", "mirror")


class GitHubConfirmRequired(GitHubOpError):
    """Eşitleme (mirror) var olan depodan dosya sileceği için kullanıcı onayı gerekiyor."""

    def __init__(self, repo: str, branch: str, removed: List[str]) -> None:
        self.repo, self.branch, self.removed = repo, branch, removed
        sample = ", ".join(removed[:10]) + (f" … (+{len(removed) - 10})" if len(removed) > 10 else "")
        super().__init__(
            f"Eşitleme modu {repo} ({branch}) deposundan projede olmayan {len(removed)} dosyayı silecek: {sample}. "
            "Onay olmadan işlem yapılmadı. Silmeden yüklemek için 'merge' modunu kullanın; silmeyi kullanıcı açıkça "
            "onaylarsa confirm_delete=true ile tekrar deneyin.")

    def to_dict(self) -> Dict[str, Any]:
        """Arayüz için onay bilgisi."""
        return {"confirm_required": True, "repo": self.repo, "branch": self.branch,
                "removed": self.removed[:100], "removed_count": len(self.removed), "message": str(self)}


# ---------------------------------------------------------------------------
# Dosya toplama
# ---------------------------------------------------------------------------

def _skip_reason(rel: str, size: int, app_mode: bool) -> Optional[str]:
    """Dosyanın neden yüklenmeyeceğini döndürür (yüklenecekse None)."""
    parts = rel.split("/")
    name = parts[-1].lower()
    dirs = APP_SKIP_DIRS if app_mode else SKIP_DIRS
    if any(p in dirs for p in parts[:-1]):
        return "klasör hariç"
    if name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES):
        return "geçici dosya"
    sensitive = is_sensitive_filename(rel)
    if sensitive or name.startswith("secrets"):
        return f"gizli dosya ({sensitive or 'secrets'})"
    if size > MAX_FILE_BYTES:
        return f"çok büyük ({size // (1024 * 1024)} MB)"
    return None


def collect_files(root: Path, app_mode: bool = False) -> Tuple[List[Tuple[str, Path]], List[str]]:
    """Yüklenecek dosyaları toplar.

    Args:
        root: Proje kökü.
        app_mode: Uygulamanın kendi klasörü mü (veri klasörleri de hariç tutulur).

    Returns:
        Tuple[List[Tuple[str, Path]], List[str]]: (göreli yol, tam yol) listesi ve atlanan dosyalar.

    Raises:
        GitHubOpError: Klasör yoksa, boşsa veya sınırlar aşılırsa.
    """
    if not root.is_dir():
        raise GitHubOpError(f"Kaynak klasör bulunamadı: {root}")
    files: List[Tuple[str, Path]] = []
    skipped: List[str] = []
    total = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        size = path.stat().st_size
        reason = _skip_reason(rel, size, app_mode)
        if reason:
            if reason != "klasör hariç":
                skipped.append(f"{rel} — {reason}")
            continue
        files.append((rel, path))
        total += size
    if not files:
        raise GitHubOpError("Yüklenecek dosya bulunamadı.")
    if len(files) > MAX_FILES:
        raise GitHubOpError(f"Çok fazla dosya ({len(files)} > {MAX_FILES}).")
    if total > MAX_TOTAL_BYTES:
        raise GitHubOpError(f"Proje çok büyük ({total // (1024 * 1024)} MB > {MAX_TOTAL_BYTES // (1024 * 1024)} MB).")
    return files, skipped


def single_root(folder: Path) -> Path:
    """Klasör yalnızca tek bir alt klasör içeriyorsa onu döndürür (ZIP kök klasörünü atlamak için)."""
    entries = [p for p in folder.iterdir() if p.name not in ("_degisiklikler", "__MACOSX")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return folder


def suggest_repo_name(text: str) -> str:
    """Serbest metinden geçerli bir depo adı üretir."""
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", (text or "").translate(table)).strip("-.")
    name = re.sub(r"(-guncel)+$", "", name)
    return (name or "codeagent-proje")[:100]


# ---------------------------------------------------------------------------
# GitHub REST istemcisi
# ---------------------------------------------------------------------------

class GitHubOps:
    """GitHub REST API üzerinden hazır işlemler."""

    def __init__(self, token: str) -> None:
        if not token:
            raise GitHubOpError("GitHub belirteci kayıtlı değil. Ayarlar → GitHub bölümünden ekleyin.")
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "CodeAgent"}
        self._login: Optional[str] = None

    async def _req(self, client: httpx.AsyncClient, method: str, url: str, ok: Tuple[int, ...] = (200, 201),
                   **kwargs: Any) -> httpx.Response:
        """İstek gönderir; beklenmeyen durumda anlaşılır hata fırlatır."""
        for attempt in range(3):
            try:
                resp = await client.request(method, url if url.startswith("http") else API + url,
                                            headers=self.headers, **kwargs)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise GitHubOpError(f"GitHub'a ulaşılamadı: {exc.__class__.__name__}") from exc
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code in ok:
                return resp
            if resp.status_code in (502, 503, 504) and attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            raise GitHubOpError(self._explain(resp))
        raise GitHubOpError("GitHub isteği başarısız.")

    @staticmethod
    def _explain(resp: httpx.Response) -> str:
        """GitHub hata yanıtını Türkçe açıklamaya çevirir."""
        try:
            data = resp.json()
            msg = data.get("message", "")
            errors = "; ".join(str(e.get("message") or e.get("code") or e) for e in data.get("errors", []) or [])
        except ValueError:
            msg, errors = resp.text[:200], ""
        detail = f"{msg}{' — ' + errors if errors else ''}"
        if resp.status_code == 401:
            return "GitHub belirteci geçersiz veya süresi dolmuş (401). Ayarlar → GitHub bölümünden yenileyin."
        if resp.status_code == 403 and "rate limit" in detail.lower():
            return "GitHub istek sınırı aşıldı; biraz sonra tekrar deneyin."
        if resp.status_code in (403, 404) and "Resource not accessible" in detail:
            return ("Belirtecin bu işlem için izni yok (403). Klasik belirteçte 'repo' kapsamı, fine-grained "
                    "belirteçte 'Contents: Read and write' + 'Administration: Read and write' izni gerekir.")
        return f"GitHub HTTP {resp.status_code}: {detail}"

    async def login(self, client: httpx.AsyncClient) -> str:
        """Belirtecin ait olduğu kullanıcı adı."""
        if not self._login:
            self._login = (await self._req(client, "GET", "/user")).json()["login"]
        return self._login

    async def _full_name(self, client: httpx.AsyncClient, repo: str) -> str:
        """`ad` → `kullanici/ad`; `sahip/ad` olduğu gibi kalır."""
        repo = (repo or "").strip().strip("/")
        repo = re.sub(r"^https?://github\.com/", "", repo).removesuffix(".git")
        if "/" in repo:
            owner, name = repo.split("/", 1)
        else:
            owner, name = await self.login(client), repo
        if not REPO_NAME_RE.match(name) or not REPO_NAME_RE.match(owner):
            raise GitHubOpError(f"Geçersiz depo adı: {repo!r} (harf, rakam, '.', '-', '_' kullanın).")
        return f"{owner}/{name}"

    # -- işlemler -------------------------------------------------------------

    async def create_repo(self, name: str, private: bool = True, description: str = "") -> Dict[str, Any]:
        """Depo oluşturur (ilk commit ile, böylece hemen yüklenebilir)."""
        async with httpx.AsyncClient(timeout=30) as client:
            full = await self._full_name(client, name)
            owner, repo = full.split("/", 1)
            body = {"name": repo, "private": bool(private), "description": description[:300], "auto_init": True}
            url = "/user/repos" if owner.lower() == (await self.login(client)).lower() else f"/orgs/{owner}/repos"
            data = (await self._req(client, "POST", url, json=body)).json()
            return {"repo": data["full_name"], "url": data["html_url"], "private": data["private"],
                    "default_branch": data.get("default_branch", "main")}

    async def list_repos(self, limit: int = 30) -> Dict[str, Any]:
        """Kullanıcının depolarını (son güncellenen önce) listeler."""
        async with httpx.AsyncClient(timeout=30) as client:
            data = (await self._req(client, "GET", "/user/repos",
                                    params={"per_page": min(max(limit, 1), 100), "sort": "updated"})).json()
        return {"repos": [{"repo": r["full_name"], "url": r["html_url"], "private": r["private"],
                           "updated": r.get("updated_at"), "description": r.get("description") or ""} for r in data]}

    async def create_issue(self, repo: str, title: str, body: str = "") -> Dict[str, Any]:
        """Issue açar."""
        if not title.strip():
            raise GitHubOpError("Issue başlığı boş olamaz.")
        async with httpx.AsyncClient(timeout=30) as client:
            full = await self._full_name(client, repo)
            data = (await self._req(client, "POST", f"/repos/{full}/issues",
                                    json={"title": title[:250], "body": body})).json()
        return {"repo": full, "number": data["number"], "url": data["html_url"]}

    async def search_repos(self, query: str, limit: int = 10) -> Dict[str, Any]:
        """Herkese açık depolarda arar (yıldıza göre)."""
        if not query.strip():
            raise GitHubOpError("Arama ifadesi boş olamaz.")
        async with httpx.AsyncClient(timeout=30) as client:
            data = (await self._req(client, "GET", "/search/repositories",
                                    params={"q": query, "sort": "stars", "per_page": min(max(limit, 1), 30)})).json()
        return {"total": data.get("total_count", 0), "repos": [
            {"repo": r["full_name"], "url": r["html_url"], "stars": r.get("stargazers_count", 0),
             "license": (r.get("license") or {}).get("spdx_id"), "description": (r.get("description") or "")[:200]}
            for r in data.get("items", [])]}

    async def get_file(self, repo: str, path: str, ref: str = "") -> Dict[str, Any]:
        """Depodaki bir dosyayı okur (en fazla 60.000 karakter)."""
        async with httpx.AsyncClient(timeout=30) as client:
            full = await self._full_name(client, repo)
            params = {"ref": ref} if ref else None
            data = (await self._req(client, "GET", f"/repos/{full}/contents/{path.lstrip('/')}", params=params)).json()
        if isinstance(data, list):
            return {"repo": full, "path": path, "type": "dir",
                    "entries": [{"name": e["name"], "type": e["type"], "path": e["path"]} for e in data][:300]}
        content = base64.b64decode(data.get("content", "")).decode("utf-8", "replace")
        return {"repo": full, "path": data["path"], "type": "file", "size": data.get("size"),
                "content": content[:60000], "truncated": len(content) > 60000}

    async def delete_repo(self, repo: str) -> Dict[str, Any]:
        """Depoyu siler (belirteçte 'delete_repo' izni gerekir)."""
        async with httpx.AsyncClient(timeout=30) as client:
            full = await self._full_name(client, repo)
            await self._req(client, "DELETE", f"/repos/{full}", ok=(204,))
        return {"repo": full, "deleted": True}

    async def push_project(self, root: Path, repo: str, private: bool = True, message: str = "",
                           branch: str = "", app_mode: bool = False, progress: ProgressFn = None,
                           mode: str = "merge", confirm_delete: bool = False) -> PushResult:
        """Bir klasörü tek commit olarak GitHub deposuna yükler.

        Depo yoksa oluşturulur (varsayılan özel). Dal yoksa varsayılan daldan oluşturulur.

        Modlar (yalnızca var olan, dolu depolarda fark eder; yeni/boş depo her zaman projeyle aynı olur):
          * ``merge`` (varsayılan): projedeki dosyalar eklenir/güncellenir, depoda olup projede olmayan dosyalar
            **korunur** (``base_tree``).
          * ``mirror``: depo projeyle birebir aynı yapılır; projede olmayan dosyalar yeni commit'te kaldırılır
            (geçmiş korunur). Silinecek dosya varsa ``confirm_delete=True`` olmadan **hiçbir şey yazılmaz**
            ve ``GitHubConfirmRequired`` fırlatılır (silinecek dosyaların listesiyle).

        Args:
            root: Yüklenecek klasör.
            repo: `ad` veya `sahip/ad`.
            private: Yeni depo özel mi.
            message: Commit mesajı.
            branch: Hedef dal (boş = varsayılan dal).
            app_mode: Kaynak uygulamanın kendi klasörü mü.
            progress: İlerleme bildirimi geri çağrısı.
            mode: ``merge`` | ``mirror``.
            confirm_delete: Eşitlemede dosya silinmesine kullanıcı onay verdi mi.

        Returns:
            PushResult: Sonuç.

        Raises:
            GitHubConfirmRequired: Eşitleme onaysız dosya silecekse (hiçbir şey yazılmadan).
            GitHubOpError: Herhangi bir adım başarısız olursa.
        """
        mode = (mode or "merge").strip().lower()
        if mode not in PUSH_MODES:
            raise GitHubOpError("Geçersiz yükleme modu (merge | mirror olmalı).")

        async def note(text: str) -> None:
            if progress:
                await progress(text)

        files, skipped = await asyncio.to_thread(collect_files, root, app_mode)
        await note(f"{len(files)} dosya hazırlandı" + (f", {len(skipped)} dosya atlandı" if skipped else ""))
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15)) as client:
            full = await self._full_name(client, repo)
            created = False
            resp = await self._req(client, "GET", f"/repos/{full}", ok=(200, 404))
            if resp.status_code == 404:
                owner, name = full.split("/", 1)
                login = await self.login(client)
                url = "/user/repos" if owner.lower() == login.lower() else f"/orgs/{owner}/repos"
                info = (await self._req(client, "POST", url, json={
                    "name": name, "private": bool(private), "auto_init": True,
                    "description": "CodeAgent ile yüklendi"})).json()
                created = True
                await note(f"Depo oluşturuldu: {info['full_name']} ({'özel' if info['private'] else 'herkese açık'})")
                await asyncio.sleep(1.0)  # GitHub'ın ilk commit'i hazırlaması için
            else:
                info = resp.json()
                if not (info.get("permissions") or {}).get("push", True):
                    raise GitHubOpError(f"{full} deposuna yazma izniniz yok.")
            full = info["full_name"]
            default_branch = info.get("default_branch") or "main"
            target = (branch or default_branch).strip()

            head = await self._head(client, full, default_branch)
            fresh = created or head is None  # yeni ya da boş depo: korunacak içerik yok
            if head is None:  # boş depo: ilk commit'i oluştur
                await self._req(client, "PUT", f"/repos/{full}/contents/.gitkeep",
                                json={"message": "İlk commit", "content": "", "branch": default_branch})
                head = await self._head(client, full, default_branch)
                if head is None:
                    raise GitHubOpError("Boş depo başlatılamadı.")
            if target != default_branch:
                branch_head = await self._head(client, full, target)
                if branch_head is None:
                    await self._req(client, "POST", f"/repos/{full}/git/refs",
                                    json={"ref": f"refs/heads/{target}", "sha": head})
                    await note(f"Dal oluşturuldu: {target}")
                else:
                    head = branch_head

            # Var olan içerik: merge'de korunur, mirror'da silinecekler önceden hesaplanıp onay istenir
            base_tree = await self._commit_tree(client, full, head)
            existing = set() if fresh else await self._tree_paths(client, full, base_tree)
            new_paths = {rel for rel, _ in files}
            removed: List[str] = []
            kept = 0
            if not fresh:
                extra = sorted(existing - new_paths)
                if mode == "mirror":
                    removed = extra
                    if removed and not confirm_delete:
                        raise GitHubConfirmRequired(full, target, removed)
                else:
                    kept = len(extra)

            sem = asyncio.Semaphore(BLOB_CONCURRENCY)
            done = 0
            tree: List[Dict[str, str]] = []

            async def upload(rel: str, path: Path) -> None:
                nonlocal done
                data = await asyncio.to_thread(path.read_bytes)
                async with sem:
                    blob = (await self._req(client, "POST", f"/repos/{full}/git/blobs", json={
                        "content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})).json()
                mode = "100755" if rel.endswith((".sh", ".command")) else "100644"
                tree.append({"path": rel, "mode": mode, "type": "blob", "sha": blob["sha"]})
                done += 1
                if done % 25 == 0 or done == len(files):
                    await note(f"Yüklenen dosya: {done}/{len(files)}")

            await asyncio.gather(*(upload(rel, path) for rel, path in files))
            tree.sort(key=lambda t: t["path"])
            tree_body: Dict[str, Any] = {"tree": tree}
            if not fresh and mode == "merge":
                tree_body["base_tree"] = base_tree
            tree_sha = (await self._req(client, "POST", f"/repos/{full}/git/trees", json=tree_body)).json()["sha"]
            commit = (await self._req(client, "POST", f"/repos/{full}/git/commits", json={
                "message": message.strip() or "CodeAgent: proje yüklendi", "tree": tree_sha,
                "parents": [head]})).json()["sha"]
            await self._req(client, "PATCH", f"/repos/{full}/git/refs/heads/{target}", json={"sha": commit})
            await note(f"Commit oluşturuldu: {commit[:7]} → {target}"
                       + (f" · {len(removed)} dosya kaldırıldı" if removed else "")
                       + (f" · depodaki {kept} dosya korundu" if kept else ""))
        return PushResult(repo=full, url=f"https://github.com/{full}/tree/{target}", branch=target, commit=commit,
                          uploaded=len(files), skipped=skipped, created_repo=created,
                          mode="mirror" if fresh else mode, removed=removed, kept=kept)

    async def _commit_tree(self, client: httpx.AsyncClient, full: str, commit_sha: str) -> str:
        """Bir commit'in kök ağacının SHA'sı."""
        data = (await self._req(client, "GET", f"/repos/{full}/git/commits/{commit_sha}")).json()
        return str(data["tree"]["sha"])

    async def _tree_paths(self, client: httpx.AsyncClient, full: str, tree_sha: str) -> set:
        """Ağaçtaki tüm dosya yolları (özyinelemeli)."""
        data = (await self._req(client, "GET", f"/repos/{full}/git/trees/{tree_sha}",
                                params={"recursive": "1"})).json()
        if data.get("truncated"):
            raise GitHubOpError("Depo çok büyük olduğu için mevcut dosya listesi alınamadı; 'merge' modunu kullanın.")
        return {t["path"] for t in data.get("tree", []) if t.get("type") == "blob"}

    async def _head(self, client: httpx.AsyncClient, full: str, branch: str) -> Optional[str]:
        """Dalın son commit'i (dal yoksa / depo boşsa None)."""
        resp = await self._req(client, "GET", f"/repos/{full}/git/ref/heads/{branch}", ok=(200, 404, 409))
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data.get("object", {}).get("sha") if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# Model araçları (OpenAI function şemaları)
# ---------------------------------------------------------------------------

TOOL_PREFIX = "github_ops__"

TOOLS: List[Dict[str, Any]] = [
    {"type": "function", "function": {
        "name": f"{TOOL_PREFIX}push_project",
        "description": ("HAZIR İŞLEM — bir projeyi GitHub'a yükler (depo yoksa oluşturur, tüm dosyaları tek commit "
                        "olarak gönderir). 'Projeyi GitHub'a yükle/gönder/push et' isteklerinde YALNIZCA bunu kullan; "
                        "dosyaları tek tek yüklemeye çalışma. source: sistem mesajındaki 'Yüklenebilir kaynaklar' "
                        "listesinden biri (upload:<id>, run:<id> veya app)."),
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string", "description": "upload:<id> | run:<id> | app"},
            "repo": {"type": "string", "description": "Depo adı ('ad' veya 'sahip/ad'). Belirtilmediyse proje adından üret."},
            "private": {"type": "boolean", "description": "Yeni depo özel mi (varsayılan true)."},
            "message": {"type": "string", "description": "Commit mesajı."},
            "branch": {"type": "string", "description": "Hedef dal (boş = varsayılan dal)."},
            "mode": {"type": "string", "enum": ["merge", "mirror"],
                     "description": ("merge (VARSAYILAN): dosyaları ekler/günceller, depodaki diğer dosyaları korur. "
                                     "mirror: depoyu projeyle birebir aynı yapar, projede olmayan dosyaları SİLER — "
                                     "yalnızca kullanıcı açıkça 'eşitle/aynala/fazlaları sil' derse.")},
            "confirm_delete": {"type": "boolean",
                               "description": ("Yalnızca mirror'da, araç silinecek dosyaları listeleyip onay istedikten "
                                               "sonra KULLANICI açıkça onaylarsa true. Kendi kararınla true yapma.")}},
            "required": ["source", "repo"]}}},
    {"type": "function", "function": {
        "name": f"{TOOL_PREFIX}create_repo",
        "description": "HAZIR İŞLEM — yeni GitHub deposu oluşturur.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "private": {"type": "boolean"}, "description": {"type": "string"}},
            "required": ["name"]}}},
    {"type": "function", "function": {
        "name": f"{TOOL_PREFIX}list_repos",
        "description": "HAZIR İŞLEM — kullanıcının GitHub depolarını listeler.",
        "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}}}},
    {"type": "function", "function": {
        "name": f"{TOOL_PREFIX}create_issue",
        "description": "HAZIR İŞLEM — bir depoda issue açar.",
        "parameters": {"type": "object", "properties": {
            "repo": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["repo", "title"]}}},
    {"type": "function", "function": {
        "name": f"{TOOL_PREFIX}search_repos",
        "description": "HAZIR İŞLEM — herkese açık GitHub depolarında arar (yıldız sırasıyla, lisans bilgisiyle).",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": f"{TOOL_PREFIX}get_file",
        "description": "HAZIR İŞLEM — bir GitHub deposundan dosya veya klasör listesini okur.",
        "parameters": {"type": "object", "properties": {
            "repo": {"type": "string"}, "path": {"type": "string"}, "ref": {"type": "string"}},
            "required": ["repo", "path"]}}},
]

# Hazır işlemlerle aynı işi yapan düşük seviyeli GitHub MCP araçları: hazır işlemler varken modele gösterilmez
# (modelin 'push_files', 'create_or_update_file' gibi araçlarla dosya dosya yükleme denemesini önler).
OVERLAPPING_MCP_TOOLS = {"push_files", "create_or_update_file", "create_repository", "create_branch",
                         "search_repositories", "get_file_contents", "create_issue"}

SYSTEM_NOTE = (
    "\n\nGITHUB HAZIR İŞLEMLERİ: GitHub ile ilgili isteklerde önce `github_ops__*` araçlarını kullan. "
    "Bir projeyi GitHub'a yüklemek TEK adımdır: `github_ops__push_project(source, repo)`. Dosyaları tek tek yükleme, "
    "git komutu önerme, kullanıcıdan ek bilgi isteme: depo adı verilmediyse proje adından üret, gizlilik belirtilmediyse "
    "özel (private) depo kullan. Kaynak belirsizse listedeki en yeni kaynağı seç. İşlem bitince depo bağlantısını ver. "
    "Var olan bir depoya yüklerken varsayılan mod 'merge'dir (depodaki diğer dosyalar korunur); 'mirror' modunu "
    "yalnızca kullanıcı depoyu projeyle eşitlemek / fazla dosyaları silmek istediğini açıkça söylerse kullan. Araç "
    "silinecek dosyaları listeleyip onay isterse listeyi kullanıcıya göster ve onayını bekle; onay gelmeden "
    "confirm_delete=true gönderme. "
    "Depoyu silme veya herkese açık yapma gibi geri alınamaz işlemleri yalnızca kullanıcı açıkça isterse yap."
)


def describe_sources(sources: List[Dict[str, str]]) -> str:
    """Sistem mesajına eklenecek kaynak listesi."""
    if not sources:
        return ""
    lines = [f"- {s['id']}: {s['label']}" for s in sources]
    return "\nYüklenebilir kaynaklar (en yenisi önce):\n" + "\n".join(lines)
