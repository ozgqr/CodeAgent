<!-- FILE: CHANGELOG.md -->
# Changelog

## 1.6.3: Open-source release preparation

- All Markdown documentation is now in English: README, CHANGELOG, API_CONTRACT, SECURITY, CONTRIBUTING.
- New `DISCLAIMER.md` (no warranty / limitation of liability / AI output / third-party services / trademarks).
- New `THIRD_PARTY_NOTICES.md` (licenses of the direct dependencies).
- `LICENSE`: MIT, copyright line updated.
- **PyMuPDF (AGPL-3.0) removed from the required dependencies.** PDFs are read with pypdf (BSD-3-Clause). PyMuPDF is
  still used automatically if you install it yourself.
- Comments in `backend/.env.example`, `backend/requirements.txt` and `.gitignore` translated to English.

## 1.6.2: GitHub push mode (merge / mirror)

- **Pushing to an existing repository no longer deletes files by default.** There is a new `mode` option:
  - `merge` (default): project files are added/updated; files that exist in the repository but not in the project
    are kept (via `base_tree`).
  - `mirror`: the repository is made identical to the project. If files would be deleted, **nothing is written** and
    the list of files to delete is returned. Deletion happens only with `confirm_delete=true` (in the UI: the
    "Mirror and delete N files" button).
  - New or empty repositories end up identical to the project in both modes.
- The model tool `github_ops__push_project` also accepts `mode` / `confirm_delete`.
  - It uses `mirror` only when the user explicitly asks to mirror.
  - It never deletes without confirmation; only a real boolean `true` is accepted.
- The Push to GitHub dialog now has a "Merge (recommended) / Mirror" choice and shows the list of files that would be
  deleted. The result shows how many files were kept or removed.

## 1.6.1

- All messages in the start/setup console windows are in English: the dependency check, `baslat.bat`,
  `openwithphoneaccess.bat` and `kurulum.bat`. Backend logs are in English too (e.g. "MCP server started",
  "Database ready").
- The phone sign-in (access token) screen uses the UI language selected on the computer, and the computer's language
  is also used after sign-in. `/api/auth/check` now returns a `language` field.

## 1.6.0: Built-in GitHub operations, phone access settings, automatic installation

- **Built-in GitHub operations:** for requests like "push this project to GitHub", the model no longer tries to upload
  files one by one through MCP or to write git commands.
  - Instead it calls built-in operations: `github_ops__push_project`, `create_repo`, `list_repos`, `create_issue`,
    `search_repos`, `get_file`.
  - A push is a single step: the repository is created if missing (**private** by default), all files are sent as one
    commit, and the link is returned.
  - GitHub MCP tools that do the same job are hidden in these chats. Other MCP tools (PRs, merging branches, etc.)
    stay available.
- **Sources:** an upload attached to the chat (ZIP/folder), a finished agent project, or the application itself.
  `.env`, databases, key files, `node_modules`, `.venv` and app data are never pushed.
- **One-click push from the UI:** a "Push to GitHub" dialog (source, repository name, private/public, branch, commit
  message). It opens from finished projects in the right panel, from each upload in the Disk Manager, and from
  Settings → GitHub.
- **Settings → Phone access:**
  - Shows the LAN mode status and the address to open on the phone.
  - Manages the access token: show/copy, generate a new one, or set your own.
  - The token is now persistent (it no longer changes on every start) and is stored in the secret store. It is shown
    in plain text only on the computer running the app.
- **Automatic dependency installation (`backend/check_deps.py`):** on every start, `baslat.bat`,
  `openwithphoneaccess.bat` and `kurulum.bat`:
  - verify all Python packages by importing them, and install missing or broken ones (one by one if the bulk install
    fails);
  - run `npm install` when `package.json` changed or `node_modules` is missing;
  - warn when Node.js/npx is missing.

  `baslat.bat` also creates `.venv` itself if it does not exist.
- New API: `GET /api/github/sources`, `POST /api/github/push`, `GET /api/access`, `POST /api/access/token`.

## 1.5.2: Security review

- **DNS rebinding protection:** the backend accepts only `localhost` / IP-address `Host` headers. Vite's
  `allowedHosts: true` was removed. A malicious domain pointed at 127.0.0.1 can no longer reach the app, and through
  MCP run commands.
- **Cross-site request (CSRF) protection:** state-changing requests with a foreign `Origin` are rejected. For example,
  a visited web page can no longer send a test email, cancel the agent or upload files in the background.
- **Secrets in uploaded projects:**
  - The contents of `.env`, `*.pem`, `*.key` and database files are never sent to the model.
  - API keys, tokens, passwords and private-key blocks in other files are masked. This is skipped when the secret
    guard is turned off in Settings.
  - In edit mode these files are never patched.
- `?token=` values are written as `***` in the access log.
- When secrets are moved to the secure store, the database backup (`.db.bak`) is refreshed, so no plain-text key
  remains in the old backup.
- NVIDIA "DEGRADED function cannot be invoked" and 410 (removed model) errors are shown with a clear message and are
  not retried pointlessly.

## 1.5.1

- The backend did not start when `cryptography` / `keyring` were not installed (`ModuleNotFoundError: cryptography`).
  - Both are now optional. If they are missing, secrets are written to a temporary fallback file
    (`secrets.masked.json`).
  - Once the packages are installed, the values are moved to the secure store automatically.
- `baslat.bat` / `openwithphoneaccess.bat` warn when package installation fails. `openwithphoneaccess.bat` now also
  installs missing packages.

## 1.5.0: Fixing and completing "Part D"

Most features added in "Part D" were present in the code but never called; some would have crashed if called.

**Fixed / completed**
- **LAN access token:** the protection was not active, for three reasons: `AuthMiddleware` was not added to the app,
  `LAN_MODE` was never set, and the UI could not send a token.
  - It also trusted the first `X-Forwarded-For` entry, so it could be bypassed with a header, and every request
    coming through the UI server (5173) was treated as local.
  - Rewritten. Added: a sign-in screen in the UI; the token on all requests, EventSource streams and download links;
    and `openwithphoneaccess.bat` (random token, LAN_MODE, correct IP detection, backend on 127.0.0.1 only).
- **Two-stage (hierarchical) planning:** it was never called, `json` was not imported, and "detail" mode called itself
  forever.
  - It now kicks in automatically when the single-pass plan fails or hits the 60-file limit: first a module contract,
    then a file plan per module, up to 200 files.
  - Network/quota errors do not take this path.
- **Impact analysis:** `ast` was not imported and the function was never called. In edit mode, the model is now told
  which other files use the names of the file it is changing. The unused `_enclosing_block` was removed.
- **JS/TS validation** was not wired up. Had it been, `npx --yes tsc` would have downloaded the wrong "tsc" package
  from npm, and `node --check` gives false errors on .ts/.tsx files.
  - Now only plain JS is checked, with a safe `node --check`, as part of static validation.
- **MCP tool selection:** only the constants existed. With 40+ tools, the 20 most relevant to the message are now sent.
- **Secret store:** fixed three bugs:
  - the Fernet backend never loaded saved values from disk (they were lost on every restart);
  - `SECRET_STORAGE_BACKEND` was not read;
  - migration deleted values from the database without verifying them.
- The email download link uses `PUBLIC_BASE_URL`. The link to the non-existent `/api/uploads/{id}/download` was removed.
- New-project runs are also written to the chat as a request plus a completion summary.
- The unused and broken `backend/routers/` (a broken copy of main.py) was removed.
- `requirements.txt`: unused `python-magic`, `pydantic-settings` and `email-validator` removed.

## 1.4.0: Fixing and completing "Parts A–C"

The "Part A/B/C" upgrades, made with the app's own edit mode, had left the project unable to build or start. This
release fixes those errors, completes the half-finished features and fixes the root causes in the edit engine that
led to them.

**Fixed bugs**
- `backend/main.py`:
  - the same endpoints had been added four times (`/api/runs/{id}/cleanup` ×4, GitHub token endpoints ×3,
    `download_run` ×2);
  - `Setting` and `datetime` were undefined;
  - it imported non-existent modules (`cleanup_service`, `GitHubMCPHelper`).

  Now there is one clean set of endpoints.
- `backend/mcp_client.py`: `MCP_MANAGER = MCPManager()` was indented inside the class, so the app never started.
- `cleanup_service.py`: circular import, wrong folder paths, and rules that could delete intentionally identical files
  like `__init__.py` or `*_v2.py` files. Rewritten with preview, dual output, restore and a report.
- Broken UI files, rewritten:
  - `RightPanel.tsx` and `useStudioStore.ts` contained `=======` merge markers and broken JSX;
  - `en.json` was invalid JSON (1,915 lines, a half-written key);
  - `SetupWizard.tsx` and the mobile components relied on non-existent APIs and icons.
- Other broken files:
  - `kurulum.bat` exited on its first line because helper functions were defined at the top;
  - `ci.yml` was invalid YAML because of `<write>` tags;
  - `API_CONTRACT.md` was missing 40 lines;
  - the README mentioned a `CODEAGENT_WORKSPACE` variable that does not exist in the code.
- `requirements.txt`: unused PyGithub removed (GitHub is verified with httpx).

**Completed features**
- Turkish/English UI and a mobile UI (Auto/Desktop/Mobile).
- 3-step setup wizard.
- GitHub connection indicator with reconnect; the token is passed to the GitHub MCP server automatically.
- Cleanup of unnecessary files (dual output + restore).
- Secret guard (Approve/Redact/Cancel).
- ntfy.sh notifications.
- One-click MCP setup.

**Edit mode (root-cause fixes)**
- The ZIP's root folder is treated as the project root, and the output is packed with the same root name, so nested
  `-guncel` folders no longer appear. Earlier `_degisiklikler/` reports are no longer mixed into the project.
- During windowed processing, a function, class or endpoint that already exists is not added again; additions from
  earlier windows are reported to the model.
- Patches whose REPLACE contains merge markers, breaks JSON, or unbalances `{}`/`()`/`[]` are rolled back and
  requested again.
- In the guarded full rewrite, the content-loss threshold went from 40% to 10%.
- CRLF line endings are preserved (no doubled CR on Windows).
- `<write …>` wrappers and header lines consisting only of a file path are removed from generated files.

## 1.3.0: Updating an existing project

- **Agentic mode + ZIP = edit mode** (`backend/project_editor.py`).
  - The uploaded project is used as the base. The agent reads its files, makes a change plan, applies the changes on
    top of the existing code as SEARCH/REPLACE patches, and returns the updated project as a ZIP.
  - Previously, Agentic mode only appended the attached files to the end of the prompt as text and generated a new
    project from scratch.
- Edit mode safeguards:
  - The model can request extra files (2 rounds).
  - Large files are processed in 260-line windows.
  - Patches that do not match are requested again with error feedback.
  - Patches that break syntax are rolled back.
  - Rewrites that lose content or contain placeholders are rejected.
- Validation repairs only problems introduced by the change. The uploaded project is never executed.
- Delivery:
  - the updated ZIP, `_degisiklikler/RAPOR.md` (report) and `fark.diff` (diff);
  - a summary and download links in the chat;
  - in the right panel: M/N/D badges, a "changed only" filter, a per-file diff view and `.diff` download.
- New endpoint `GET /api/agent/runs/{id}/diff`. `POST /api/agent/runs` accepts `base_upload_id`. The columns
  `agent_runs.mode` and `agent_runs.base_upload_id` are added automatically.

## 1.2.2: LLM reliability

- **Quota error (429 "maximum messages exceeded")** is no longer retried. Previously it spun for about 75 s, and every
  attempt could consume quota. An "NVIDIA usage quota exhausted" explanation is shown immediately. Short rate limits
  (Retry-After) are still waited out and retried.
- **Error messages are no longer sent back to the model:** failed turns (the ⚠️ error reply plus the question that
  caused it) are removed from the history. The model no longer imitates earlier errors and "refuses" requests, and
  roles always alternate.
- **Richer file context:**
  - In 1.2.0 the model received only the directory tree, so models without tool support said "I can't see the files".
  - Now the contents of important files are added together with the tree (budget: 48,000 characters).
  - ZIPs attached in agent mode are sent with their contents too.
- **Timeout** raised back from 1.2.1's 120 s to 300 s (large models can queue for a long time). It still does not
  silently retry for minutes.
- **Model list** updated with the real IDs from the account: `nvidia/nemotron-3-ultra-550b-a55b`,
  `nvidia/nemotron-3.5-super-vl-120b-a12b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, `nvidia/nemotron-3.5-bolt-e4b`.

## 1.2.1: Fixes

- **500 error on file upload:** if the `aiofiles` package was not installed, every upload returned 500.
  - The dependency was removed; chunked disk writes now use the standard library.
  - On unexpected errors the UI shows the error name, plus the install command when a package is missing.
  - Missing parser packages are printed to the console at startup.
- **Endless spinner:** when the model sent no data, the app waited 5 min × 4 attempts without showing an error. Now a
  clear error is shown after `LLM_READ_TIMEOUT` (default 120 s) without retrying. Every LLM request is logged with the
  model, message/tool counts and context size.
- **`baslat.bat`:**
  - `--reload` removed (`.py` files in uploaded ZIPs or written by the agent restarted the server);
  - it switches to the project folder wherever it is run from;
  - it installs missing packages automatically.

## 1.2.0: Upload infrastructure

**Problem:** even a 160 KB ZIP caused a "context limit exceeded" error, because chat attachments were added to the
prompt as raw text up to 60,000 tokens (≈216k characters). The upload limit was 10 MB, and files were read entirely
into memory.

- **Index-first context:**
  - Uploads are saved under `workspace/uploads/<upload_id>/`; only the directory tree and a summary go into the prompt
    (at most 16,000 characters).
  - The model reads files in 200-line chunks with the `workspace__read_file`, `workspace__search` and
    `workspace__list_files` tools. Later messages on the branch inherit the uploads.
  - Models without tool support are retried without tools, and the first chunk of any file named in the message is
    added.
  - Measured: with a 544 KB unpacked test project, the system prompt was **2,914 characters**.
- **100 MB limit** (`MAX_UPLOAD_SIZE_MB`) with streamed 1 MB disk writes. Exceeding the limit returns 413 and deletes
  the partial file.
- **New parsers** (`backend/services/file_parser.py`):
  - XLSX → Markdown table, CSV/TSV, JSON/YAML/XML validation.
  - IPYNB (base64 outputs skipped), DOCX headings/tables, PDF.
  - Safe ZIP extraction: Zip Slip, symlink and zip-bomb protection; `node_modules/.venv/.git/dist` etc. are skipped.
- **Disk management:**
  - `GET/DELETE /api/uploads`, `DELETE /api/uploads/{id}`, and chunked read and search endpoints.
  - In the UI: a "Disk / Uploaded files" dialog, "Delete from disk" on the attachment badge, and upload progress bars.
- Project (RAG) uploads also go up to 100 MB and are streamed to disk. ZIP members are indexed one by one.
- Database: the `messages.upload_ids` column is added automatically at startup (existing data is kept).
- New packages: `openpyxl`, `PyYAML`, `pypdf` (`aiofiles` from 1.2.0 was removed in 1.2.1).

## 1.1.0: Debugging and repair

The original package did not work because it had been generated piece by piece and merged incorrectly. In this
release, every module was restructured around a consistent API contract (`API_CONTRACT.md`), keeping the file layout
from the original specification.

### Main bugs found

**Backend**
- `main.py`: two different versions had been concatenated.
  - Line 771 had an `if` without a body, and a second `from __future__` caused a SyntaxError.
  - The same routes (`/api/chat/stream`, `/api/settings`, `/api/chats` …) were defined twice with different schemas.
  - `BackgroundTasks`, used in the second half, was not imported.
- `validator.py`: the whole module was written twice (`from __future__` in the middle of the file → SyntaxError), and
  `source` was undefined.
- `file_processor.py`: a `=======` merge marker; methods such as `__init__` / `_extract_content` were defined three
  times.
- `long_project_engine.py`: `ast`, `aiofiles` and `get_setting` were undefined; `finalize_project`,
  `_generate_file_chunk` and `_build_chunk_prompt` were defined twice.
- `notifier.py`: `Tuple` was undefined. `mcp_client.py`: `__all__` contained `MCP_SERVER_CONFIG`, which did not exist.
- `database.py`: `add_message` used `msg.id` (None) before flushing; circular foreign key between Chat and Message.
- Pinned old package versions (numpy 1.26, pydantic 2.7.4) could not be installed on Python 3.12+.
  `sentence-transformers` pulled in PyTorch unnecessarily.

**Frontend**
- `ChatArea.tsx` and `ProjectAndSettingsModals.tsx` were written twice (duplicate imports/exports).
- Non-existent modules were imported: `@types/api`, `@utils/api`, `@utils/format`.
- The store was purely local and never connected to the chat stream, agent, MCP or project endpoints.
- In persisted state, nested `Map` objects were written to JSON as `{}` and could not be restored.
- `@codesandbox/sandpack-react/dist/index.css` (missing in v2) was imported. `postcss.config.js` was missing, so
  Tailwind was not compiled.

### Verification

- Backend: `pyflakes` clean. 38 end-to-end tests with a mock LLM and a mock MCP server, covering:
  - settings, styles, RAG upload, chat streaming, `<think>` parsing;
  - branching/regeneration, artifact versioning, the MCP tool loop, the refiner;
  - the agent: continuation of truncated output + merge_overlap, import-error patch repair, live sandbox output;
  - pause/resume/cancel, partial download, ZIP/TXT, the 10 MB limit, the 20 MB email rule.
- Frontend: `tsc -b` (strict) without errors and `vite build` succeeds. Chat, branching, artifacts, the agent flow and
  all dialogs were tested in the browser with Playwright, without console errors.
