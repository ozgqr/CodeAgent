<!-- FILE: API_CONTRACT.md -->

# CodeAgent (AI Studio): Backend ↔ Frontend API Contract

All endpoints use the `/api` prefix. Request and response bodies are JSON, except file uploads, which use
`multipart/form-data`.

- IDs (`id`) are integers.
- Dates are ISO-8601 (UTC) strings.
- Errors have the form `{"detail": "description"}`.

The TypeScript counterparts are in `frontend/src/lib/api.ts`. Some user-facing messages returned by the backend are in
Turkish.

## Common schemas

```jsonc
// Settings (GET response; secret fields are masked)
{
  "api_key_set": true, "api_key_masked": "nvapi-****abcd",
  "base_url": "https://integrate.api.nvidia.com/v1",
  "model": "nvidia/nemotron-3-ultra-550b-a55b",
  "available_models": [{"id": "nvidia/nemotron-3-ultra-550b-a55b", "label": "Nemotron 3 Ultra"}],
  "temperature": 0.6, "max_tokens": 4096, "chunk_token_budget": 15000,
  "strict_mode": false, "email_on_complete": false,
  "smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_use_tls": true,
  "smtp_user": "", "smtp_password_set": false, "smtp_from": "", "smtp_to": "",
  "language": "tr|en", "github_token_set": false, "github_token_masked": "",
  "ntfy_topic": "", "ntfy_server": "https://ntfy.sh", "workspace_dir": "", "setup_done": true,
  "secret_guard": "warn|off",
  "max_upload_mb": 100, "attach_char_budget": 48000          // read-only (.env)
}
// SettingsUpdate (PUT body; every field is optional). api_key / smtp_password / github_token are sent as plain text;
// an empty value leaves the stored secret unchanged. `clear_github_token: true` removes the GitHub token.

// Style
{ "id": 1, "name": "Concise", "description": "...", "prompt": "...", "is_builtin": true }

// Project
{ "id": 1, "name": "...", "description": "...", "custom_instructions": "...",
  "file_count": 3, "created_at": "...", "updated_at": "..." }

// ProjectFile
{ "id": 1, "project_id": 1, "filename": "a.pdf", "mime_type": "application/pdf",
  "size_bytes": 1024, "status": "ready|processing|error", "chunk_count": 12,
  "token_count": 3400, "error": null, "created_at": "..." }

// Chat
{ "id": 1, "title": "...", "project_id": null, "style_id": 1,
  "active_leaf_id": 12, "created_at": "...", "updated_at": "..." }

// Message (a node of the chat tree)
{ "id": 12, "chat_id": 1, "parent_id": 11, "role": "user|assistant",
  "content": "...", "reasoning": "...",
  "tool_calls": [{"id": "call_1", "name": "fs__read_file", "server": "fs",
                  "arguments": {}, "result": "...", "is_error": false}],
  "artifacts": [{"key": "login-page", "type": "html|react|svg", "title": "...",
                 "content": "...", "version": 2}],
  "upload_ids": ["3f9a1c2b7d4e5f60"],                     // disk uploads attached to this user message
  "model": "...", "prompt_tokens": 100, "completion_tokens": 200, "created_at": "..." }

// UploadInfo (workspace/uploads/<upload_id>/)
{ "upload_id": "3f9a1c2b7d4e5f60", "name": "project.zip", "type": "archive|file",
  "created_at": "...", "file_count": 42, "readable_count": 41, "total_lines": 12717,
  "original_size": 186819, "disk_size": 498951, "entry_points": ["project/main.py"],
  "manifests": ["project/requirements.txt"], "warnings": ["Skipped folders: node_modules (120 files)"],
  "manifest": "### Uploaded project archive … Directory tree: …" }   // only in the POST response

// McpServer
{ "id": 1, "name": "filesystem", "command": "npx", "args": ["-y", "..."], "env": {},
  "enabled": true, "status": "running|stopped|error", "error": null,
  "tools": [{"name": "read_file", "description": "...", "input_schema": {}}] }

// AgentRun
{ "id": 3, "name": "todo-api", "prompt": "...", "status":
  "queued|planning|generating|validating|packaging|paused|completed|failed|cancelled",
  "strict_mode": true, "send_email": true, "progress": 45.0,
  "mode": "create|edit", "base_upload_id": null,          // edit: an uploaded project is being updated
  "total_files": 8, "done_files": 4, "error": null, "zip_ready": false,
  "email_status": "pending|sent|failed|skipped|null",
  "created_at": "...", "finished_at": null }

// AgentEvent
{ "id": 77, "run_id": 3, "ts": "...", "kind": "plan|file|ast|imports|todo|sandbox|stdout|stderr|patch|rewrite|info|warning|error|done",
  "message": "...", "file": "app/main.py", "data": {} }
```

## Endpoints

### Health, access and settings

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/api/health` | – | `{status, version, llm_configured}` (no token required) |
| GET | `/api/auth/check` | – | `{required, authorized, token_given, language}` (no token required). `language` is the UI language selected on the host, used by the phone sign-in screen |
| GET | `/api/access` | – | `{lan_mode, protected, local, token, token_masked, token_set, token_source: "env"\|"settings"\|"none", phone_urls[]}`. `token` is filled only for requests from the host computer |
| POST | `/api/access/token` | `{token}` (8–128 chars, no whitespace or quotes) or `{regenerate: true}` | Same as `GET /api/access`. **Host computer only** (remote requests → 403). Takes effect immediately |
| GET | `/api/settings` | – | `Settings` |
| PUT | `/api/settings` | `SettingsUpdate` | `Settings` |
| POST | `/api/settings/test-llm` | `{api_key?, base_url?, model?}` | `{ok, message, model_listed}` (`/models` + a 1-token request) |
| POST | `/api/settings/test-email` | – | `{ok, message}` |
| POST | `/api/settings/test-ntfy` | – | `{ok, message}` (test notification to the saved topic) |
| POST | `/api/security/scan` | `{text}` | `{blocking, findings, sanitized, enabled}` |

### Styles, projects, chats

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/api/styles` | – | `Style[]` |
| POST | `/api/styles` | `{name, description, prompt}` | `Style` |
| PUT | `/api/styles/{id}` | `{name?, description?, prompt?}` | `Style` |
| DELETE | `/api/styles/{id}` | – | `{ok}` |
| GET | `/api/projects` | – | `Project[]` |
| POST | `/api/projects` | `{name, description?, custom_instructions?}` | `Project` |
| PUT | `/api/projects/{id}` | `{name?, description?, custom_instructions?}` | `Project` |
| DELETE | `/api/projects/{id}` | – | `{ok}` |
| GET | `/api/projects/{id}/files` | – | `ProjectFile[]` |
| POST | `/api/projects/{id}/files` | multipart `file` | `ProjectFile` |
| DELETE | `/api/projects/{id}/files/{file_id}` | – | `{ok}` |
| GET | `/api/chats` | `?project_id=` | `Chat[]` |
| POST | `/api/chats` | `{title?, project_id?, style_id?}` | `Chat` |
| PUT | `/api/chats/{id}` | `{title?, project_id?, style_id?, active_leaf_id?}` | `Chat` |
| DELETE | `/api/chats/{id}` | – | `{ok}` |
| GET | `/api/chats/{id}/messages` | – | `{chat: Chat, messages: Message[]}` (whole tree, flat list) |
| POST | `/api/chats/{id}/attachments` | multipart `file` | *(legacy, compatibility)* `UploadInfo` + `{filename, text, token_count, truncated}`. `text` is now the budgeted manifest |
| POST | `/api/chats/{id}/stream` | `ChatStreamRequest` | **SSE** (see below) |

### Uploads

| Method | Path | Body / query | Response |
|---|---|---|---|
| POST | `/api/uploads` | multipart `file` (≤ `MAX_UPLOAD_SIZE_MB`, streamed to disk) | `UploadInfo` + `manifest` |
| GET | `/api/uploads` | – | `{items: UploadInfo[], count, total_size, total_files, root}` |
| DELETE | `/api/uploads` | – | `{ok, deleted, freed_bytes}` (clear all) |
| GET | `/api/uploads/{upload_id}` | – | `UploadInfo` + `files: [{path, size, kind, lines, readable, warning?}]` |
| DELETE | `/api/uploads/{upload_id}` | – | `{ok, freed_bytes}` |
| GET | `/api/uploads/{upload_id}/file` (alias `/api/upload/…`) | `?path=&start_line=1&end_line=200` | `{path, start_line, end_line, total_lines, content, truncated, next_start}` (≤400 lines, ≤`MAX_READ_CHARS`) |
| GET | `/api/uploads/{upload_id}/search` (alias `/api/upload/…`) | `?q=&regex=false&path=&limit=50` | `{query, results: [{path, line, text}], truncated, files_searched}` |

### MCP

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/api/mcp/servers` | – | `McpServer[]` |
| POST | `/api/mcp/servers` | `{config: string}` (JSON text, Claude Desktop format) | `McpServer[]` |
| PUT | `/api/mcp/servers/{id}` | `{enabled}` | `McpServer` |
| POST | `/api/mcp/servers/{id}/restart` | – | `McpServer` |
| DELETE | `/api/mcp/servers/{id}` | – | `{ok}` |
| POST | `/api/mcp/quick-setup` | `{servers: ["filesystem"\|"desktop-commander"\|"github"], workspace_dir?}` | `{servers: McpServer[], warnings}` |

### GitHub

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/api/github/status` | – | `{connected, token_set, token_masked, user, api_ok, checked_at, message, mcp_configured, mcp_enabled, mcp_running, mcp_tools, mcp_error}` (the token is verified once on the first call) |
| POST | `/api/github/test` | – | Re-verifies the token and restarts the GitHub MCP server with it → status |
| GET | `/api/github/sources` | `?chat_id=` | `{sources: [{id, label, name}]}`. `id` is `upload:<id>`, `run:<id>` (finished agent project) or `app` (this application, excluding `data/`, `workspace/`, `.env`) |
| POST | `/api/github/push` | `{source, repo, private=true, message?, branch?, mode="merge"\|"mirror", confirm_delete=false}` | `{repo, url, branch, commit, uploaded_files, skipped[], skipped_count, created_repo, mode, removed[], removed_count, kept_count}` |

`POST /api/github/push`: no AI is involved; the push is a fixed operation.

- `repo` is `name` (created in the token owner's account if missing) or `owner/name`.
- **`merge`** (default): files are added/updated using `base_tree`; files in the repository that are not in the
  project are **kept** (`kept_count`).
- **`mirror`**: the branch is made identical to the project.
  - If this would delete files and `confirm_delete` is not `true`, **nothing is written**. The response is 200 with
    `{confirm_required: true, repo, branch, removed[], removed_count, message}`.
  - Deleted files remain in the commit history.
- New or empty repositories always end up identical to the project.
- Errors: missing token or invalid source → 400. GitHub 401/403/rate-limit errors are returned with an explanation.
- Never uploaded: `.env*` files (except examples), keys, databases, `secrets*` files, `node_modules`, `.venv`, `.git`,
  build output and caches.
- Limits: 50 MB per file, 5,000 files, 500 MB in total.

### Prompt refiner and agent

| Method | Path | Body / query | Response |
|---|---|---|---|
| POST | `/api/refine/questions` | `{prompt}` | `{needs_clarification, questions: [{id, question, options[], hint}], source}` |
| POST | `/api/refine/spec` | `{prompt, answers: [{question, answer}], skipped}` | `{spec}` |
| POST | `/api/agent/runs` | `{prompt, name?, chat_id?, strict_mode, send_email, base_upload_id?, security_action?}` | `AgentRun`. With `base_upload_id` the run is in **edit mode** |
| GET | `/api/agent/runs` | – | `AgentRun[]` |
| GET | `/api/agent/runs/{id}` | – | `{run, plan, files: [{path, lines, bytes, status}], tree}`. `status`: `done\|pending` (new project) or `unchanged\|modified\|created\|deleted\|pending` (edit) |
| GET | `/api/agent/runs/{id}/diff` | `?path=` (empty = all) | `{path, status, diff, added, removed}` (edit mode only) |
| GET | `/api/agent/runs/{id}/events` | – | **SSE** (EventSource; history + live) |
| GET | `/api/agent/runs/{id}/file` | `?path=` | `{path, content}` |
| POST | `/api/agent/runs/{id}/pause` · `/resume` · `/cancel` | – | `AgentRun` |
| DELETE | `/api/agent/runs/{id}` | – (finished runs only) | `{ok}` |
| GET | `/api/agent/runs/{id}/download` | `?format=zip\|txt\|diff\|original\|cleaned\|cleanup` | File (output so far). `diff`: edit mode only. The edit-mode ZIP contains `_degisiklikler/RAPOR.md` (report) and `fark.diff` (diff) |
| GET | `/api/agent/runs/{id}/cleanup` | `?preview=true` | `CleanupStatus` (preview: files that would be removed, without changing anything) |
| POST | `/api/agent/runs/{id}/cleanup` | – | Clean up: the original is kept in `runs/<id>/cleanup/original`, plus `<name>_original.zip` and `<name>_cleaned.zip` |
| POST | `/api/agent/runs/{id}/cleanup/restore` | – | Restore the original |

`CleanupStatus`: `{has_cleanup, restored, removed: [{path, reason, size, kept?}], removed_count, suspects: [...],
duplicate_groups, original_size, cleaned_size, space_saved, original_zip, cleaned_zip, created_at?, restored_at?}`.
Cleaning up a run that is still running returns 409.

### `ChatStreamRequest`

```jsonc
{
  "content": "user message",             // ignored when regenerate_from is set
  "parent_id": 11,                       // parent of the new message (null = root). Editing = new sibling under the same parent.
  "regenerate_from": null,               // a user message id: only produce a new assistant reply (sibling branch)
  "temperature": 0.6, "style_id": 2, "use_tools": true,
  "upload_ids": ["3f9a1c2b7d4e5f60"],    // files/archives uploaded with POST /api/uploads
  "attachments": [],                     // legacy: raw text attachments (trimmed to the budget)
  "security_action": null                // "approve" | "redact" after a 409 secret_detected
}
```

**Context rule (index-first):** raw file contents are not dumped into the prompt.

- The prompt gets a compact manifest (directory tree, summary, entry points) for the `upload_ids` of all user messages
  on the branch, newest 5 only.
- File contents are then added within the `MAX_ATTACH_CHARS` budget (default 48,000 characters), in this order:
  files named in the message, entry points, project files, then other readable files. Trimmed files carry a note.
- The contents of `.env`, key and database files are never included, and secrets in other files are masked.
- The model reads further with built-in tools:
  - `workspace__read_file(upload_id, path, start_line, end_line)`
  - `workspace__search(upload_id, query, path_filter)`
  - `workspace__list_files(upload_id, prefix)`

  Their tool events use `server: "workspace"`.
- When tools are enabled and a GitHub token is saved, the `github_ops__*` tools (see below) are added.
- If the model does not support tool calling, the request is retried without tools.

### Chat SSE events (`event: <name>\ndata: <json>\n\n`)

| Event | Data |
|---|---|
| `user_message` | `{message: Message}` |
| `assistant_start` | `{parent_id}` |
| `reasoning` | `{delta}` |
| `token` | `{delta}` |
| `tool_call` | `{id, name, server, arguments}` |
| `tool_result` | `{id, result, is_error}` |
| `usage` | `{prompt_tokens, completion_tokens, context_tokens}` |
| `done` | `{message: Message}` |
| `error` | `{message}` |

### Agent SSE events

| Event | Data |
|---|---|
| `event` | `AgentEvent` |
| `run` | `AgentRun` (when status/progress changes) |
| `plan` | Plan JSON. Hierarchical planning first sends `{"contract": ...}` (module contract), then `{"plan": ...}` |
| `end` | `AgentRun` (the stream closes) |

## Secret-leak guard

`POST /api/chats/{id}/stream` and `POST /api/agent/runs` accept `security_action?: "approve"|"redact"`.

When the guard is enabled and the text contains a blocking secret without a decision, the response is **409**:

```json
{"detail": {"code": "secret_detected", "message": "...", "findings": [{"type": "", "label": "", "masked": "", "blocking": true, "line": 1}]}}
```

The client asks the user and resends the request with `security_action`. With `redact`, values are masked as `****last4`.

## LAN mode and authentication

With `LAN_MODE=true` and a token (`APP_ACCESS_TOKEN` or the persistent token in the secret store):

- Every `/api` request except `/api/health` and `/api/auth/check` needs `Authorization: Bearer <token>` or
  `?token=<token>`, unless it comes from the host computer. Otherwise the response is **401**.
- EventSource streams and download links use `?token=`.
- Requests with a foreign `Host` header (DNS rebinding) or a foreign or `null` `Origin` on state-changing requests
  (CSRF) are rejected with **403**.

## Edit mode (Agentic + uploaded project)

1. Upload the ZIP with `POST /api/uploads`.
2. Start the run with `POST /api/agent/runs` and the body `{prompt: "what should change", base_upload_id, chat_id}`.
   - With `chat_id`, the request is added to the chat as a user message.
   - When the run finishes, an assistant message with a summary and download links is written below it.
   - New-project runs started with `chat_id` behave the same way.
3. Events:
   - `plan`: the change plan.
   - `file`: `data.action` is `modify|create|delete`, plus `added/removed`.
   - `patch`, `rewrite`.
   - `ast` / `imports`: only problems introduced by the change.
   - `sandbox`: skipped, because uploaded projects are never executed.
4. The uploaded originals are never modified. The working copy is `runs/<id>/project`; the comparison copy is
   `runs/<id>/original`.
5. If the ZIP contains a single root folder (ignoring an earlier `_degisiklikler/`), that folder is the project root.
   Plan and diff paths are relative to it, and the output ZIP uses the same root folder name (`plan.zip_top`).

## Model tools (`github_ops__*`)

These tools are offered in chat when tools are enabled and a GitHub token is saved. GitHub MCP tools that do the same
job (`push_files`, `create_or_update_file`, `create_repository`, `create_branch`, `search_repositories`,
`get_file_contents`, `create_issue`) are hidden in that case.

| Tool | Arguments |
|---|---|
| `github_ops__push_project` | `source, repo, private?, message?, branch?, mode?, confirm_delete?`. `mode` defaults to `merge`. `mirror` is used only when the user explicitly asks, and `confirm_delete` is accepted only as a real boolean `true` after the user confirmed the listed deletions |
| `github_ops__create_repo` | `name, private?, description?` |
| `github_ops__list_repos` | `limit?` |
| `github_ops__create_issue` | `repo, title, body?` |
| `github_ops__search_repos` | `query, limit?` |
| `github_ops__get_file` | `repo, path, ref?` |

`GITHUB_API_URL` overrides the API base URL (GitHub Enterprise / testing).
