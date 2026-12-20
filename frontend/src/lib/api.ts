// FILE: frontend/src/lib/api.ts
// Backend sözleşmesinin (API_CONTRACT.md) TypeScript karşılığı ve HTTP/SSE yardımcıları.

export interface ModelOption { id: string; label: string }

export interface Settings {
  api_key_set: boolean;
  api_key_masked: string;
  base_url: string;
  model: string;
  available_models: ModelOption[];
  temperature: number;
  max_tokens: number;
  chunk_token_budget: number;
  strict_mode: boolean;
  email_on_complete: boolean;
  smtp_host: string;
  smtp_port: number;
  smtp_use_tls: boolean;
  smtp_user: string;
  smtp_password_set: boolean;
  smtp_from: string;
  smtp_to: string;
  max_upload_mb: number;
  attach_char_budget: number;
  language: 'tr' | 'en';
  github_token_set: boolean;
  github_token_masked: string;
  ntfy_topic: string;
  ntfy_server: string;
  workspace_dir: string;
  setup_done: boolean;
  secret_guard: 'off' | 'warn';
}

export type SettingsUpdate = Partial<Omit<Settings, 'api_key_set' | 'api_key_masked' | 'available_models' | 'smtp_password_set'
  | 'max_upload_mb' | 'attach_char_budget' | 'github_token_set' | 'github_token_masked'>> & {
  api_key?: string;
  smtp_password?: string;
  github_token?: string;
  clear_github_token?: boolean;
};

export interface GitHubStatus {
  connected: boolean; token_set: boolean; token_masked: string; user: string | null; api_ok: boolean | null;
  checked_at: string | null; message: string; mcp_configured: boolean; mcp_enabled: boolean; mcp_running: boolean;
  mcp_tools: number; mcp_error: string | null;
}

export interface AccessInfo {
  lan_mode: boolean; protected: boolean; local: boolean; token: string; token_masked: string; token_set: boolean;
  token_source: 'env' | 'settings' | 'none'; phone_urls: string[];
}

export interface GitHubSource { id: string; label: string; name: string }
export interface GitHubPushResult {
  repo: string; url: string; branch: string; commit: string; uploaded_files: number; skipped: string[];
  skipped_count: number; created_repo: boolean; mode: PushMode; removed: string[]; removed_count: number; kept_count: number;
}
export type PushMode = 'merge' | 'mirror';
/** Eşitleme (mirror) var olan depodan dosya silecekse dönen onay isteği (hiçbir şey yazılmamıştır). */
export interface GitHubPushConfirm {
  confirm_required: true; repo: string; branch: string; removed: string[]; removed_count: number; message: string;
}

export interface CleanupItem { path: string; reason: string; size: number; kept?: string }
export interface CleanupStatus {
  has_cleanup: boolean; restored: boolean; removed: CleanupItem[]; removed_count: number; suspects: CleanupItem[];
  duplicate_groups: string[][]; original_size: number; cleaned_size: number; space_saved: number;
  original_zip: string | null; cleaned_zip: string | null; created_at?: string; restored_at?: string; dry_run?: boolean;
}

/** Gizli bilgi koruması bulgusu (409 secret_detected). */
export interface SecretFinding { type: string; label: string; masked: string; blocking: boolean; line: number }
export type SecurityAction = 'approve' | 'redact';

export interface Style { id: number; name: string; description: string; prompt: string; is_builtin: boolean }

export interface Project {
  id: number; name: string; description: string; custom_instructions: string;
  file_count: number; created_at: string; updated_at: string;
}

export interface ProjectFile {
  id: number; project_id: number; filename: string; mime_type: string; size_bytes: number;
  status: 'ready' | 'processing' | 'error'; chunk_count: number; token_count: number;
  error: string | null; created_at: string;
}

export interface Chat {
  id: number; title: string; project_id: number | null; style_id: number | null;
  active_leaf_id: number | null; created_at: string; updated_at: string;
}

export interface ToolCallInfo {
  id: string; name: string; server: string; arguments: Record<string, unknown>;
  result: string | null; is_error: boolean;
}

export type ArtifactType = 'html' | 'react' | 'svg';
export interface Artifact { key: string; type: ArtifactType; title: string; content: string; version: number }

export interface Message {
  id: number; chat_id: number; parent_id: number | null; role: 'user' | 'assistant';
  content: string; reasoning: string; tool_calls: ToolCallInfo[]; artifacts: Artifact[]; upload_ids?: string[];
  model: string; prompt_tokens: number; completion_tokens: number; created_at: string;
}

export interface McpTool { name: string; description: string; input_schema: Record<string, unknown> }
export interface McpServer {
  id: number; name: string; command: string; args: string[]; env: Record<string, string>;
  enabled: boolean; status: 'running' | 'stopped' | 'error' | 'starting'; error: string | null; tools: McpTool[];
}

export interface RefineQuestion { id: string; question: string; options: string[]; hint: string }

export type RunStatus = 'queued' | 'planning' | 'generating' | 'validating' | 'packaging' | 'paused' | 'completed' | 'failed' | 'cancelled';
export interface AgentRun {
  id: number; name: string; prompt: string; chat_id: number | null; status: RunStatus;
  strict_mode: boolean; send_email: boolean; mode?: 'create' | 'edit'; base_upload_id?: string | null; progress: number; total_files: number; done_files: number;
  error: string | null; zip_ready: boolean; email_status: string | null; created_at: string; finished_at: string | null;
}
export interface PlanFile { path: string; purpose: string; estimated_lines: number; depends_on: string[]; public_api: string[] }
export interface ProjectPlan {
  name: string; summary: string; language: string; entry_point: string; run_instructions: string; files: PlanFile[];
}
export interface AgentEvent {
  id: number; run_id: number; ts: string; kind: string; message: string; file: string | null; data: Record<string, unknown>;
}
export type RunFileStatus = 'done' | 'pending' | 'unchanged' | 'modified' | 'created' | 'deleted';
export interface RunFile { path: string; lines: number; bytes: number; status: RunFileStatus }
export interface RunDiff { path: string | null; status: string; diff: string; added: number; removed: number }
export interface TreeNode { name: string; path: string; type: 'dir' | 'file'; size?: number; children?: TreeNode[] }
export interface RunDetail { run: AgentRun; plan: ProjectPlan | null; files: RunFile[]; tree: TreeNode }

export interface UploadInfo {
  upload_id: string; name: string; type: 'archive' | 'file' | 'unknown'; created_at: string | null;
  file_count: number; readable_count: number; total_lines: number; original_size: number; disk_size: number;
  entry_points: string[]; manifests: string[]; warnings: string[]; manifest?: string;
}
export interface UploadList { items: UploadInfo[]; count: number; total_size: number; total_files: number; root: string }
export interface UploadFileChunk {
  path: string; start_line: number; end_line: number; total_lines: number; content: string; truncated: boolean; next_start: number | null;
}

export class ApiError extends Error {
  status: number;
  /** Gizli bilgi bulunduğunda (409) kullanıcıya gösterilecek bulgular. */
  findings?: SecretFinding[];
  constructor(status: number, message: string, findings?: SecretFinding[]) {
    super(message);
    this.status = status;
    this.findings = findings;
  }
}

export function isSecretWarning(err: unknown): err is ApiError & { findings: SecretFinding[] } {
  return err instanceof ApiError && err.status === 409 && Array.isArray(err.findings);
}

/** FastAPI hata gövdesini (`detail`: metin | doğrulama listesi | nesne) ApiError'a çevirir. */
function errorFromBody(status: number, fallback: string, data: unknown): ApiError {
  const detail = (data as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string') return new ApiError(status, detail);
  if (Array.isArray(detail)) {
    return new ApiError(status, detail.map((d: { msg?: string; loc?: unknown[] }) =>
      `${(d.loc ?? []).slice(1).join('.')}${d.loc && d.loc.length > 1 ? ': ' : ''}${d.msg ?? ''}`).join(', ') || fallback);
  }
  if (detail && typeof detail === 'object') {
    const obj = detail as { message?: string; findings?: SecretFinding[] };
    return new ApiError(status, obj.message ?? fallback, obj.findings);
  }
  return new ApiError(status, fallback);
}

// ---------------------------------------------------------------------------
// LAN modu erişim belirteci (telefon vb. başka cihazlardan erişimde)
// ---------------------------------------------------------------------------

const TOKEN_KEY = 'codeagent_access_token';
let accessToken: string | null = (() => {
  try { return localStorage.getItem(TOKEN_KEY); } catch { return null; }
})();
let unauthorizedHandler: (() => void) | null = null;

export function getAccessToken(): string | null { return accessToken; }
export function setAccessToken(token: string | null): void {
  accessToken = token && token.trim() ? token.trim() : null;
  try {
    if (accessToken) localStorage.setItem(TOKEN_KEY, accessToken);
    else localStorage.removeItem(TOKEN_KEY);
  } catch { /* özel mod */ }
}
/** 401 alındığında çağrılır (arayüz giriş ekranını gösterir). */
export function onUnauthorized(handler: () => void): void { unauthorizedHandler = handler; }

function authHeaders(): Record<string, string> {
  return accessToken ? { Authorization: `Bearer ${accessToken}` } : {};
}

/** EventSource ve indirme bağlantıları başlık gönderemediği için belirteci `?token=` olarak ekler. */
export function withToken(url: string): string {
  if (!accessToken || !url.startsWith('/api/')) return url;
  return `${url}${url.includes('?') ? '&' : '?'}token=${encodeURIComponent(accessToken)}`;
}

function handleUnauthorized(status: number): void {
  if (status === 401) unauthorizedHandler?.();
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, headers: authHeaders() };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.headers = { ...authHeaders(), 'Content-Type': 'application/json' };
    init.body = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(url, init);
  } catch {
    throw new ApiError(0, 'Sunucuya ulaşılamadı. Backend çalışıyor mu? (http://127.0.0.1:8000)');
  }
  if (!res.ok) {
    let data: unknown = null;
    try {
      data = await res.json();
    } catch {
      /* gövde JSON değil */
    }
    handleUnauthorized(res.status);
    throw errorFromBody(res.status, `${res.status} ${res.statusText}`, data);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => request<{ status: string; version: string; llm_configured: boolean }>('GET', '/api/health'),
  accessStatus: () => request<AccessInfo>('GET', '/api/access'),
  accessSetToken: (b: { token?: string; regenerate?: boolean }) => request<AccessInfo>('POST', '/api/access/token', b),
  authCheck: () => request<{ required: boolean; authorized: boolean; token_given: boolean; language?: 'tr' | 'en' }>('GET', '/api/auth/check'),
  getSettings: () => request<Settings>('GET', '/api/settings'),
  saveSettings: (u: SettingsUpdate) => request<Settings>('PUT', '/api/settings', u),
  testEmail: () => request<{ ok: boolean; message: string }>('POST', '/api/settings/test-email'),
  testLlm: (b: { api_key?: string; base_url?: string; model?: string }) =>
    request<{ ok: boolean; message: string; model_listed: boolean | null }>('POST', '/api/settings/test-llm', b),
  testNtfy: () => request<{ ok: boolean; message: string }>('POST', '/api/settings/test-ntfy'),
  securityScan: (text: string) =>
    request<{ blocking: boolean; findings: SecretFinding[]; sanitized: string; enabled: boolean }>('POST', '/api/security/scan', { text }),
  githubStatus: () => request<GitHubStatus>('GET', '/api/github/status'),
  githubSources: (chatId: number | null) =>
    request<{ sources: GitHubSource[] }>('GET', `/api/github/sources${chatId != null ? `?chat_id=${chatId}` : ''}`),
  githubPush: (b: { source: string; repo: string; private: boolean; message?: string; branch?: string;
    mode?: PushMode; confirm_delete?: boolean }) =>
    request<GitHubPushResult | GitHubPushConfirm>('POST', '/api/github/push', b),
  githubTest: () => request<GitHubStatus>('POST', '/api/github/test'),
  mcpQuickSetup: (b: { servers: ('filesystem' | 'desktop-commander' | 'github')[]; workspace_dir?: string }) =>
    request<{ servers: McpServer[]; warnings: string[] }>('POST', '/api/mcp/quick-setup', b),

  listStyles: () => request<Style[]>('GET', '/api/styles'),
  createStyle: (s: { name: string; description: string; prompt: string }) => request<Style>('POST', '/api/styles', s),
  deleteStyle: (id: number) => request<{ ok: boolean }>('DELETE', `/api/styles/${id}`),

  listProjects: () => request<Project[]>('GET', '/api/projects'),
  createProject: (p: { name: string; description?: string; custom_instructions?: string }) => request<Project>('POST', '/api/projects', p),
  updateProject: (id: number, p: Partial<Pick<Project, 'name' | 'description' | 'custom_instructions'>>) =>
    request<Project>('PUT', `/api/projects/${id}`, p),
  deleteProject: (id: number) => request<{ ok: boolean }>('DELETE', `/api/projects/${id}`),
  listProjectFiles: (id: number) => request<ProjectFile[]>('GET', `/api/projects/${id}/files`),
  uploadProjectFile: (id: number, file: File, onProgress?: (p: UploadProgress) => void) =>
    uploadWithProgress<ProjectFile>(`/api/projects/${id}/files`, file, onProgress),
  deleteProjectFile: (pid: number, fid: number) => request<{ ok: boolean }>('DELETE', `/api/projects/${pid}/files/${fid}`),

  listChats: () => request<Chat[]>('GET', '/api/chats'),
  createChat: (c: { title?: string; project_id?: number | null; style_id?: number | null }) => request<Chat>('POST', '/api/chats', c),
  updateChat: (id: number, c: Partial<Pick<Chat, 'title' | 'project_id' | 'style_id' | 'active_leaf_id'>>) =>
    request<Chat>('PUT', `/api/chats/${id}`, c),
  deleteChat: (id: number) => request<{ ok: boolean }>('DELETE', `/api/chats/${id}`),
  getMessages: (id: number) => request<{ chat: Chat; messages: Message[] }>('GET', `/api/chats/${id}/messages`),
  uploadFile: (file: File, onProgress?: (p: UploadProgress) => void) => uploadWithProgress<UploadInfo>('/api/uploads', file, onProgress),
  listUploads: () => request<UploadList>('GET', '/api/uploads'),
  deleteUpload: (id: string) => request<{ ok: boolean; freed_bytes: number }>('DELETE', `/api/uploads/${encodeURIComponent(id)}`),
  clearUploads: () => request<{ ok: boolean; deleted: number; freed_bytes: number }>('DELETE', '/api/uploads'),
  readUploadFile: (id: string, path: string, start = 1, end?: number) =>
    request<UploadFileChunk>('GET', `/api/uploads/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}&start_line=${start}${end ? `&end_line=${end}` : ''}`),

  listMcp: () => request<McpServer[]>('GET', '/api/mcp/servers'),
  addMcp: (config: string) => request<McpServer[]>('POST', '/api/mcp/servers', { config }),
  toggleMcp: (id: number, enabled: boolean) => request<McpServer>('PUT', `/api/mcp/servers/${id}`, { enabled }),
  restartMcp: (id: number) => request<McpServer>('POST', `/api/mcp/servers/${id}/restart`),
  deleteMcp: (id: number) => request<{ ok: boolean }>('DELETE', `/api/mcp/servers/${id}`),

  refineQuestions: (prompt: string) =>
    request<{ needs_clarification: boolean; questions: RefineQuestion[] }>('POST', '/api/refine/questions', { prompt }),
  refineSpec: (prompt: string, answers: { question: string; answer: string }[], skipped: boolean) =>
    request<{ spec: string }>('POST', '/api/refine/spec', { prompt, answers, skipped }),

  startRun: (b: { prompt: string; name?: string; chat_id?: number | null; strict_mode: boolean; send_email: boolean;
    base_upload_id?: string | null; security_action?: SecurityAction }) =>
    request<AgentRun>('POST', '/api/agent/runs', b),
  listRuns: () => request<AgentRun[]>('GET', '/api/agent/runs'),
  getRun: (id: number) => request<RunDetail>('GET', `/api/agent/runs/${id}`),
  getRunFile: (id: number, path: string) =>
    request<{ path: string; content: string }>('GET', `/api/agent/runs/${id}/file?path=${encodeURIComponent(path)}`),
  pauseRun: (id: number) => request<AgentRun>('POST', `/api/agent/runs/${id}/pause`),
  resumeRun: (id: number) => request<AgentRun>('POST', `/api/agent/runs/${id}/resume`),
  cancelRun: (id: number) => request<AgentRun>('POST', `/api/agent/runs/${id}/cancel`),
  downloadUrl: (id: number, format: 'zip' | 'txt' | 'diff' | 'original' | 'cleaned' | 'cleanup') =>
    withToken(`/api/agent/runs/${id}/download?format=${format}`),
  getRunDiff: (id: number, path: string) => request<RunDiff>('GET', `/api/agent/runs/${id}/diff?path=${encodeURIComponent(path)}`),
  cleanupStatus: (id: number, preview = false) =>
    request<CleanupStatus>('GET', `/api/agent/runs/${id}/cleanup${preview ? '?preview=true' : ''}`),
  cleanupRun: (id: number) => request<CleanupStatus>('POST', `/api/agent/runs/${id}/cleanup`),
  cleanupRestore: (id: number) => request<CleanupStatus>('POST', `/api/agent/runs/${id}/cleanup/restore`),
};

// ---------------------------------------------------------------------------
// İlerleme göstergeli yükleme (XMLHttpRequest; fetch yükleme ilerlemesi bildirmez)
// ---------------------------------------------------------------------------

export interface UploadProgress { loaded: number; total: number; phase: 'uploading' | 'processing' }

export function uploadWithProgress<T>(url: string, file: File, onProgress?: (p: UploadProgress) => void): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = new FormData();
    form.append('file', file);
    xhr.open('POST', url);
    const token = getAccessToken();
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.({ loaded: e.loaded, total: e.total, phase: 'uploading' });
    };
    xhr.upload.onload = () => onProgress?.({ loaded: file.size, total: file.size, phase: 'processing' });
    xhr.onload = () => {
      let data: unknown = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* gövde JSON değil */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as T);
      else {
        handleUnauthorized(xhr.status);
        reject(errorFromBody(xhr.status, xhr.status === 413 ? 'Dosya yükleme sınırını aşıyor.' : `${xhr.status} ${xhr.statusText}`, data));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, 'Yükleme sırasında bağlantı koptu.'));
    xhr.send(form);
  });
}

// ---------------------------------------------------------------------------
// Sohbet akışı (POST + SSE gövdesi)
// ---------------------------------------------------------------------------

export interface ChatStreamRequest {
  content: string;
  parent_id: number | null;
  regenerate_from?: number | null;
  temperature?: number;
  style_id?: number | null;
  use_tools?: boolean;
  upload_ids?: string[];
  attachments?: { filename: string; text: string }[];
  security_action?: SecurityAction;
}

export type ChatStreamEvent =
  | { event: 'user_message'; data: { message: Message } }
  | { event: 'assistant_start'; data: { parent_id: number } }
  | { event: 'reasoning'; data: { delta: string } }
  | { event: 'token'; data: { delta: string } }
  | { event: 'tool_call'; data: { id: string; name: string; server: string; arguments: Record<string, unknown> } }
  | { event: 'tool_result'; data: { id: string; result: string; is_error: boolean } }
  | { event: 'usage'; data: { prompt_tokens: number; completion_tokens: number; context_tokens: number } }
  | { event: 'done'; data: { message: Message } }
  | { event: 'error'; data: { message: string } };

/** `fetch` ile POST yapıp SSE çerçevelerini ayrıştırır. */
export async function streamChat(
  chatId: number,
  body: ChatStreamRequest,
  onEvent: (e: ChatStreamEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`/api/chats/${chatId}/stream`, {
      method: 'POST',
      headers: { ...authHeaders(), 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if ((err as Error).name === 'AbortError') return;
    throw new ApiError(0, 'Sunucuya ulaşılamadı.');
  }
  if (!res.ok || !res.body) {
    let data: unknown = null;
    try {
      data = await res.json();
    } catch {
      /* yok say */
    }
    handleUnauthorized(res.status);
    throw errorFromBody(res.status, `${res.status}`, data);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
      let sep: number;
      while ((sep = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, sep);
        buffer = buffer.slice(sep + 2);
        let event = 'message';
        const dataLines: string[] = [];
        for (const line of frame.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (!dataLines.length) continue;
        try {
          onEvent({ event, data: JSON.parse(dataLines.join('\n')) } as ChatStreamEvent);
        } catch {
          /* bozuk çerçeve */
        }
      }
    }
  } catch (err) {
    if ((err as Error).name !== 'AbortError') throw err;
  }
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

export function estimateTokens(text: string): number {
  return text ? Math.ceil(text.length / 3.6) : 0;
}
