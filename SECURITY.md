# Security

CodeAgent (AI Studio) is a **single-user, local** application. Its security model assumes that you run it on a
computer and network you trust. Please read this before exposing it to other devices.

## What you should know

- **`baslat.bat`** starts the backend and the UI for **this computer only** (`127.0.0.1`).
- **`openwithphoneaccess.bat`** (LAN mode) makes the UI available to your local network:
  - The backend still listens on `127.0.0.1` only.
  - Every `/api` request from another device needs the **access token** (`Authorization: Bearer …` or `?token=`).
    Tokens are compared in constant time.
  - The real client address is taken from the **last** `X-Forwarded-For` entry added by the Vite proxy, and only
    when the socket peer is loopback. Client-supplied entries are ignored.
  - The token is persistent and stored in the secret store. You can manage it under **Settings → Phone access**
    (plain text is shown only on the host computer), or override it with `APP_ACCESS_TOKEN`.
  - **The token and all traffic travel over plain HTTP.** Do not use LAN mode on public or untrusted networks
    (cafés, schools, hotels).
- **Requests from the host computer itself (loopback) are not authenticated.** Other local users or malware on the
  same computer could reach the API. Browser-based attacks are blocked by the Host/Origin checks below.
- **Secrets** (LLM API key, GitHub token, SMTP password):
  - Stored in the OS credential store via `keyring` (Windows Credential Manager, macOS Keychain, Secret Service), or
    in a Fernet-encrypted file (`SECRET_STORAGE_BACKEND=fernet`, `FERNET_KEY`).
  - If neither `keyring` nor `cryptography` is installed, they are temporarily kept **base64-encoded only (not
    encrypted)** in `backend/data/secrets.masked.json`. They are moved to the secure store automatically once the
    packages are installed. `check_deps.py` installs them on start.
  - Secrets are masked in the UI and in API responses and are not written to logs (`?token=` values are redacted in
    the access log).
  - `backend/data/`, `workspace/` and `.env` are listed in `.gitignore`. **Never commit them.**
- **Generated code:** new projects created by the agent are run briefly (15 s) on this computer for validation, in a
  separate process group with a restricted environment. **This is not a container or VM.** Projects uploaded for
  editing are **never executed**.
- **MCP servers** run as local processes with your permissions. Some, such as Desktop Commander, can execute arbitrary
  commands. Add only servers you trust.
- **GitHub push:**
  - New repositories are private by default.
  - On existing repositories the default `merge` mode never deletes files.
  - `mirror` mode lists the files it would delete and requires explicit confirmation.
  - `.env`, keys, databases and secret files are never uploaded.

## Built-in protections

- `Host` header check against DNS rebinding (only `localhost` / IP addresses, extendable with `ALLOWED_HOSTS`).
- `Origin` check against CSRF on state-changing requests.
- **Secret-leak guard:**
  - Outgoing messages are scanned for API keys, tokens, private keys, connection strings and password assignments.
  - When something is found, you choose **Approve / Redact / Cancel** (configurable in Settings).
- **Uploaded projects:**
  - The contents of `.env`, key and database files are never sent to the model.
  - Secrets found in other files are masked.
- ZIP uploads: protection against Zip Slip, symlinks and zip bombs. XML `ENTITY` declarations are not parsed (XXE).
- Path-traversal protection on all upload/run file endpoints. Model tools can only access the uploads of the current chat.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Report them privately:

- through GitHub's **"Report a vulnerability"** (Security → Advisories) on this repository, or
- by contacting the maintainer directly.

This is a volunteer project; fixes are provided on a best-effort basis, without any guarantee or service level.
See [DISCLAIMER.md](DISCLAIMER.md).
