# Third-party notices

CodeAgent's own source code is licensed under the [MIT License](LICENSE).

This repository does **not** bundle third-party packages. They are downloaded by the user from PyPI and npm at install
time (`kurulum.bat`, `baslat.bat`, `pip`, `npm install`), and each package remains under its own license.

The table below lists the direct dependencies and the licenses declared at the time of writing. Always check the
package's own metadata for the authoritative license.

## Python (`backend/requirements.txt`)

| Package | License |
|---|---|
| fastapi | MIT |
| uvicorn | BSD-3-Clause |
| SQLAlchemy | MIT |
| aiosqlite | MIT |
| pydantic | MIT |
| httpx | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| python-dotenv | BSD-3-Clause |
| python-docx | MIT |
| pytesseract | Apache-2.0 |
| Pillow | MIT-CMU (HPND) |
| chromadb | Apache-2.0 |
| openpyxl | MIT |
| PyYAML | MIT |
| pypdf | BSD-3-Clause |
| keyring | MIT |
| cryptography | Apache-2.0 OR BSD-3-Clause |

**PyMuPDF (AGPL-3.0)** is intentionally **not** a dependency. The code uses it only if you install it yourself
(`pip install PyMuPDF`), and otherwise falls back to pypdf. If you install it, its AGPL-3.0 / commercial license
terms apply to your use of that package.

## Frontend (`frontend/package.json`)

| Package | License |
|---|---|
| react, react-dom | MIT |
| @codesandbox/sandpack-react | Apache-2.0 |
| react-markdown, remark-gfm, remark-math, rehype-katex | MIT |
| katex | MIT |
| lucide-react | ISC |
| zustand | MIT |
| clsx | MIT |
| vite, @vitejs/plugin-react, tailwindcss, postcss, autoprefixer (dev) | MIT |
| typescript (dev) | Apache-2.0 |

## External tools and services (not distributed)

| Item | Notes |
|---|---|
| Tesseract OCR | Apache-2.0. Optional; installed separately by the user |
| MCP servers (`@modelcontextprotocol/server-filesystem`, `@modelcontextprotocol/server-github`, `@wonderwhy-er/desktop-commander`) | Downloaded at run time with `npx` only if you enable them; each under its own license |
| Google Fonts (Inter, JetBrains Mono, Source Serif 4) | SIL Open Font License 1.1. Loaded from `fonts.googleapis.com` by `frontend/index.html`; your browser contacts Google when the UI loads. Remove the `<link>` tags to use system fonts instead |
| CodeSandbox Sandpack bundler | Online service used for the artifact preview |
| LLM providers, GitHub, ntfy.sh, SMTP providers | Third-party services under their own terms (see [DISCLAIMER.md](DISCLAIMER.md)) |
