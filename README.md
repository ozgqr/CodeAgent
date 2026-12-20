<!-- FILE: README.md -->
# CodeAgent (AI Studio) v1.6.3

**CodeAgent** is a single-user, local-first AI workspace. It combines:

- a streaming chat interface with live Artifacts preview,
- local RAG and MCP tools,
- LAN mobile access and one-click GitHub push,
- an autonomous coding agent.

> Designed primarily for Windows, with Linux and macOS support. The user interface is available in English and Turkish.

> **Disclaimer:** This is an independent hobby / community project, provided **"AS IS", without any warranty**.
> You use it entirely at your own risk. See [License & Disclaimer](#license--disclaimer).

---

## Features

### Chat & interface
- **Streaming chat:** real-time responses, `<think>` reasoning display, LaTeX (KaTeX) and copyable code blocks.
- **Message branching:** edit an earlier message to start a parallel branch, regenerate responses and switch between versions.
- **Live Artifacts preview:** Sandpack/iframe preview for HTML, React and SVG output, with version history.
- **Writing styles:** 4 built-in styles plus your own.
- **Bilingual and mobile-ready:** switch the UI between English and Turkish; responsive layout (`Auto / Desktop / Mobile`).
- **3-step setup wizard:** API key test, workspace/MCP setup, GitHub and notifications.

### Files, projects & RAG
- **Uploads up to 100 MB:** streaming uploads for PDF, DOCX, XLSX/CSV, JSON, YAML, XML, IPYNB, images (OCR) and 60+ code file extensions.
- **Safe archive handling:** protection against Zip Slip, symlinks and zip bombs, plus a built-in Disk Manager.
- **Index-first context:** the model first gets a compact manifest and file tree. It then reads or searches files on demand with the `workspace__*` tools.
- **Projects & local RAG:** per-project custom instructions and an offline ChromaDB knowledge base.

### Autonomous coding agent
- **New project mode:** the agent runs these steps in order:
  1. Asks clarifying questions.
  2. Plans the project in a single pass, or hierarchically for large projects (up to 200 files).
  3. Generates the code in chunks.
  4. Validates it statically (Python AST, plain JS `node --check`).
  5. Repairs problems automatically with `SEARCH/REPLACE` patches.
  6. Runs the result in a sandbox with a timeout.
  7. Exports the project as ZIP/TXT.
- **Edit existing project mode:** analyses an uploaded ZIP, runs a Python impact analysis and applies windowed
  `SEARCH/REPLACE` patches. You get an updated ZIP together with `fark.diff` (the diff) and `RAPOR.md` (the report).
  Uploaded code is **never executed**.
- **Reversible cleanup:** detects leftover and duplicate files (`_old`, `_copy`, `.bak`, `__pycache__` …) and keeps both the original and the cleaned archive.
- **Live controls:** pause, resume, cancel, or download partial results at any time.

### Integrations & notifications
- **OpenAI-compatible LLMs:** defaults to NVIDIA NIM (`nvidia/nemotron-3-ultra-550b-a55b`). Any custom `base_url` works, e.g. OpenRouter, vLLM or Ollama.
- **Built-in GitHub operations:** push from the UI with one click, or ask in chat ("push this project to GitHub").
  - The chat request triggers `github_ops__push_project`, which uses the Git Data API to send everything as a
    single commit.
  - `.env` files, keys, databases, `node_modules` and `.venv` are always excluded.
  - Existing repositories default to **merge** mode, which never deletes files. **Mirror** mode makes the
    repository match the project exactly; it lists the files it would delete and asks for explicit confirmation
    first.
- **MCP (stdio) connectors:** one-click setup for the `filesystem`, `desktop-commander` and `github` servers, with automatic tool filtering.
- **Notifications:** email reports (SMTP / Gmail App Password) and instant mobile push via `ntfy.sh`.

### Security & LAN mobile access
- **Token-protected LAN mode:** `openwithphoneaccess.bat` keeps the backend bound to `127.0.0.1` and exposes the UI to phones on your local network through Vite. Access requires a persistent token, managed under **Settings → Phone access**.
- **Encrypted secret store:** API keys, SMTP passwords and GitHub tokens are stored in the OS keyring (`keyring`) or a Fernet-encrypted file, not in plain-text SQLite.
- **Secret-leak guard:** scans outgoing prompts for API keys, tokens, private keys and connection strings, and asks you to **Approve / Redact / Cancel**.
- **Hardened defaults:**
  - DNS rebinding (`Host`) and CSRF (`Origin`) protection.
  - Secrets in uploaded projects are never sent to the model.
  - Automatic `.bak` SQLite backups before schema migrations.

---

## Tech stack

| Layer | Technologies |
| :--- | :--- |
| **Backend** | Python 3.11+, FastAPI, Uvicorn, SQLAlchemy 2 (async) + aiosqlite, Pydantic 2, httpx |
| **Storage & RAG** | SQLite, ChromaDB, local filesystem (`backend/data/`, `workspace/uploads/`) |
| **Frontend** | React 18, TypeScript (strict), Vite 5, Tailwind CSS 3, Zustand, Sandpack, KaTeX |
| **Integrations** | OpenAI-compatible Chat Completions API, custom JSON-RPC 2.0 MCP stdio client, GitHub REST / Git Data API |

---

## Requirements

### Mandatory
1. **[Python 3.11+](https://www.python.org/downloads/)** (minimum 3.10). On Windows, tick **"Add python.exe to PATH"** during installation.
2. **[Node.js (LTS)](https://nodejs.org/)**, which includes `npm` and `npx`. It is required for the frontend and the MCP servers.
3. **LLM API key** from **[NVIDIA NIM](https://build.nvidia.com/)** (default) or any OpenAI-compatible provider or local server.

### Optional
- **[Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki):** reads text from uploaded images. Install the English and Turkish language packs.
- **[Git](https://git-scm.com/downloads):** to clone the repository.
- **GitHub personal access token:** needed for GitHub push and the GitHub MCP server. Scopes: `repo` for a classic token, or Contents: write (plus Administration: write to create repositories) for a fine-grained token.
- **SMTP / Gmail App Password:** for completion email reports.
- **ntfy app:** for instant push notifications on your phone (`ntfy.sh`).

---

## Quick start (Windows)

1. **Clone the repository:**
   ```cmd
   git clone https://github.com/YOUR_USERNAME/CodeAgent.git
   cd CodeAgent
   ```
2. **Run the first-time setup:**
   ```cmd
   kurulum.bat
   ```
   This script:
   - checks that Python and Node.js are installed,
   - creates `backend\.venv`,
   - installs the Python and npm dependencies,
   - creates `backend\.env` from `.env.example` (an existing `.env` is never overwritten),
   - launches the app.
3. **Daily use:**
   - **Desktop only:** `baslat.bat`, then open <http://localhost:5173>.
   - **Phone / LAN access:** `openwithphoneaccess.bat`. Open the printed URL on your phone and enter the access token.
   - **Connection diagnostics:** `teshis.bat`.

On every start, `backend/check_deps.py` checks the dependencies:
- It verifies that every Python package can actually be imported and installs any that are missing, one by one if a bulk install fails.
- It runs `npm install` when `package.json` or the lock file has changed.

On first launch the **setup wizard** opens. You can reopen it later under **Settings → Model & Agent → Open setup wizard**.

> The `.bat` file names are Turkish: *kurulum* = setup, *baslat* = start, *teshis* = diagnostics.

### Manual setup (any OS)

Run all commands from the **project root**, because modules are imported with the `backend.` prefix.

```bash
python -m venv backend/.venv
# Windows: backend\.venv\Scripts\activate      macOS/Linux: source backend/.venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env          # optional; every setting can also be entered in the UI
uvicorn backend.main:app --host 127.0.0.1 --port 8000

cd frontend && npm install && npm run dev      # http://localhost:5173
```

- Health check: <http://127.0.0.1:8000/api/health>. Interactive API docs: <http://127.0.0.1:8000/docs>.
- **Single-port mode:** after `npm run build`, the backend serves `frontend/dist` itself at <http://127.0.0.1:8000>.
- Do **not** start uvicorn with `--reload`. Uploaded projects or generated `.py` files would restart the server and interrupt running jobs.

---

## Usage

- **Chat mode:**
  - Streaming answers, a collapsible "reasoning" badge, collapsible MCP tool-call boxes, LaTeX and copyable code.
  - Editing one of your messages creates a new branch; switch with `< 1/2 >`.
  - ↻ regenerates an answer.
- **Artifacts:** when the model emits `<artifact type="html|react|svg">`, the right panel opens a live Sandpack preview.
  Updates that reuse the same `key` are kept as v1, v2, … The Sandpack bundler needs an internet connection.
- **Projects:** create a project, write custom instructions and upload files. Chats linked to the project receive the
  instructions and relevant knowledge-base excerpts.
- **Connectors (MCP):** paste Claude Desktop-style JSON, for example:
  ```json
  { "mcpServers": { "filesystem": { "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:/Users/me/Documents"] } } }
  ```
  If more than 40 tools are connected, only the 20 most relevant to each message are sent.
- **Agentic mode (new project):** describe the project, answer or skip the clarifying questions, and the agent takes
  it from there. **Strict** mode also treats TODOs and placeholders as errors.
- **Agentic mode (update an existing project):**
  1. Switch to **Agentic** mode.
  2. Attach your project **ZIP**; the button changes to **Update**.
  3. Describe the change.

  The agent then:
  - patches only the lines it needs to change, adds and deletes files, and repairs only the problems its own change
    introduced;
  - returns the updated ZIP (with `_degisiklikler/RAPOR.md` = report and `fark.diff` = diff);
  - leaves your original upload unchanged.
- **GitHub:**
  - Save a token under **Settings → GitHub**.
  - Then either ask in chat ("push this project to GitHub") or use the **Push to GitHub** button. The button is in
    the right panel, the Disk Manager and Settings → GitHub.
  - New repositories are **private** unless you choose otherwise.
- **Phone access:**
  - Start the app with `openwithphoneaccess.bat`.
  - Open **Settings → Phone access** to see the phone URL and to show, copy, regenerate or set the access token.
  - The phone sign-in screen uses the language selected on the computer.

### Gmail App Password (for email reports)

1. Enable **2-Step Verification** at <https://myaccount.google.com/security>.
2. Create an app password at <https://myaccount.google.com/apppasswords>.
3. In **Settings → Email & Notify**, enter:
   - server `smtp.gmail.com`, port `587`, STARTTLS on;
   - your Gmail address;
   - the 16-character app password (spaces are removed automatically);
   - the recipient address.
4. Use **Save and send test email** to check it.

ZIPs under 20 MB are attached to the report. Larger ones are linked through `PUBLIC_BASE_URL` instead.

---

## Configuration

All settings can be entered in the UI. Optional defaults go in `backend/.env`; see [`backend/.env.example`](backend/.env.example).
Frequently used variables:

| Variable | Default | Purpose |
|---|---|---|
| `NVIDIA_API_KEY` / `OPENAI_API_KEY` | – | LLM API key |
| `LLM_BASE_URL` / `LLM_MODEL` | NVIDIA NIM / `nvidia/nemotron-3-ultra-550b-a55b` | Provider and model |
| `LLM_READ_TIMEOUT` | 300 | Seconds to wait for the first data from the model |
| `MAX_UPLOAD_SIZE_MB` / `MAX_ATTACH_CHARS` | 100 / 48000 | Upload limit / automatic context budget |
| `GITHUB_TOKEN` / `GITHUB_API_URL` | – / `https://api.github.com` | GitHub (Enterprise URLs supported) |
| `APP_ACCESS_TOKEN` | – | Fixed LAN token (otherwise a persistent random token is used) |
| `SECRET_STORAGE_BACKEND` / `FERNET_KEY` | keyring / – | Secret store |
| `AI_STUDIO_DATA_DIR` / `AI_STUDIO_WORKSPACE` | `backend/data` / `workspace` | Data folders (keep them out of synced folders such as OneDrive) |

The full REST/SSE contract is documented in [`API_CONTRACT.md`](API_CONTRACT.md).

---

## Project structure

```
.
├── kurulum.bat / baslat.bat / openwithphoneaccess.bat / teshis.bat   # setup / start / LAN start / diagnostics
├── API_CONTRACT.md, CHANGELOG.md, SECURITY.md, CONTRIBUTING.md, DISCLAIMER.md, THIRD_PARTY_NOTICES.md, LICENSE
├── backend/
│   ├── main.py                # FastAPI app: all endpoints, chat SSE, agent SSE, static frontend
│   ├── check_deps.py          # dependency check + automatic install
│   ├── database.py            # SQLite models, settings, migrations, secret migration
│   ├── llm_client.py          # OpenAI-compatible client, retries, <think>, tool loop
│   ├── long_project_engine.py # new-project agent (single + hierarchical planning)
│   ├── project_editor.py      # edit-existing-project agent
│   ├── validator.py           # AST/import/TODO checks, node --check, sandbox, SEARCH/REPLACE repair
│   ├── prompt_refiner.py, file_processor.py (RAG), mcp_client.py, notifier.py, project_merger.py
│   └── services/              # auth, github_ops, secret_store, security_guard, cleanup_service, file_parser, upload_store
└── frontend/src/              # React app: components/, store/, lib/api.ts, i18n/ (en.json, tr.json)
```

Code comments and docstrings are mostly in Turkish (the original author's language). Public documentation is in English.

---

## Security notes

- LAN mode runs over plain **HTTP**. Use it only on trusted home or private networks, never on public Wi-Fi.
- Requests from the host machine itself (loopback) do not require the token.
- The Python sandbox runs generated code **on your machine with your user permissions**. It is not a container or VM.
  Do not run agent jobs you do not trust.
- MCP servers such as Desktop Commander can run arbitrary commands. Enable only the servers you trust.
- Edit mode never executes uploaded code.

See [SECURITY.md](SECURITY.md) for details and for how to report a vulnerability.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: backend` | Run from the project root: `uvicorn backend.main:app` |
| "Cannot reach backend (8000)" | Check the backend window for errors. Missing packages are installed by `baslat.bat`; run it again |
| `HTTP 401/404` from the LLM | Check the API key and model ID |
| `429 maximum messages exceeded` / "quota" | Your provider quota is used up. Wait, or pick a smaller model |
| `DEGRADED function cannot be invoked` | The model is temporarily unavailable at the provider. Choose another model |
| No answer, spinner keeps turning | An error appears after `LLM_READ_TIMEOUT` (300 s). With many MCP tools, turn the "MCP tools" switch off |
| Email "authentication failed" | Use an App Password, not your normal password |
| MCP "command not found" | `npx` / `uvx` must be on PATH. Is Node.js installed? |
| GitHub indicator is red | Settings → GitHub → **Save and test connection**. A 401 means the token is invalid or expired |
| Phone cannot open the page | Same Wi-Fi network? Allow Node.js for "Private networks" in Windows Firewall |

---

## License & disclaimer

- **License:** [MIT](LICENSE). You may use, copy, modify and distribute this software freely, as long as the copyright and license notice are kept.
- **No warranty, no liability.** The software is provided **"AS IS"**, without warranty of any kind. The authors and
  contributors are **not liable** for any claim, damage or other liability arising from its use, as stated in the MIT
  license. In particular, the authors are not responsible for:
  - code generated by AI models, or the effects of running it;
  - data loss, including files deleted or changed by the agent, by MCP tools or by a GitHub push;
  - costs or quota usage on third-party services (LLM providers, GitHub, email, ntfy);
  - security incidents caused by how you deploy or expose the application;
  - your compliance with the terms of the third-party services and models you connect.
- **You are responsible** for your API keys and tokens, for reviewing AI-generated code before using it, and for
  complying with the licenses of any code or content you generate, upload or publish.
- **Not affiliated:** This project is not affiliated with, endorsed by or sponsored by NVIDIA, GitHub, Microsoft,
  Google, CodeSandbox or any other company mentioned. All product names and trademarks belong to their respective
  owners and are used for identification only.
- **Third-party software:** dependencies are installed from PyPI/npm under their own licenses. See
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The AGPL-licensed PyMuPDF is deliberately **not** a dependency;
  PDFs are read with pypdf (BSD).

The full text is in [DISCLAIMER.md](DISCLAIMER.md). Nothing in this repository is legal advice.
