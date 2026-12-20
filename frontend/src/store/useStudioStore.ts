// FILE: frontend/src/store/useStudioStore.ts
// Zustand tabanlı merkezi durum: sohbet ağacı (dallanma), akış, artifact'lar, ajan izleme, projeler, MCP ve ayarlar.
import { create } from 'zustand';
import {
  api, ApiError, formatBytes, isSecretWarning, onUnauthorized, setAccessToken, streamChat, withToken,
  type AgentEvent, type AgentRun, type Artifact, type Chat, type ChatStreamRequest, type GitHubStatus, type McpServer,
  type Message, type Project, type RefineQuestion, type RunDetail, type SecretFinding, type SecurityAction, type Settings,
  type SettingsUpdate, type Style, type ToolCallInfo, type UploadList,
} from '@/lib/api';
import { translate, type Lang } from '@/i18n/translate';

export type Mode = 'chat' | 'agent';
export type ModalKind = 'project' | 'mcp' | 'settings' | 'style' | 'disk' | 'wizard' | 'githubPush' | null;
export type LayoutMode = 'auto' | 'desktop' | 'mobile';

/** Gizli bilgi uyarısı: kullanıcı Onayla / Maskele / İptal kararı verir. */
export interface SecurityPrompt { findings: SecretFinding[]; resolve: (action: SecurityAction | null) => void }

const LANG_KEY = 'codeagent_lang';
const LAYOUT_KEY = 'codeagent_mobile_mode';

function readLocal(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}
function writeLocal(key: string, value: string): void {
  try { localStorage.setItem(key, value); } catch { /* özel mod vb. */ }
}

export interface Draft { parentId: number | null; content: string; reasoning: string; toolCalls: ToolCallInfo[] }
export interface Toast { id: number; kind: 'info' | 'error' | 'success'; text: string }
/** Diske yüklenmiş ve mesaja bağlanacak dosya/arşiv (içerik isteme ham olarak girmez). */
export interface PendingAttachment {
  upload_id: string; name: string; type: string; file_count: number; disk_size: number; manifest: string;
}

export interface RefinerState {
  open: boolean;
  stage: 'loading' | 'questions' | 'spec' | 'starting';
  prompt: string;
  questions: RefineQuestion[];
  answers: Record<string, string>;
  error: string | null;
}

interface StudioState {
  ready: boolean;
  backendOk: boolean;
  /** LAN modunda belirteç gerekiyor ve geçerli belirteç yok → giriş ekranı. */
  authNeeded: boolean;
  login: (token: string) => Promise<boolean>;
  settings: Settings | null;
  styles: Style[];
  projects: Project[];
  chats: Chat[];
  mcpServers: McpServer[];
  projectFilter: number | null;

  activeChatId: number | null;
  messages: Record<number, Message>;
  activeLeafId: number | null;
  streaming: boolean;
  pendingUser: Message | null;
  draft: Draft | null;
  abort: AbortController | null;
  contextTokens: number;
  lastUsage: { prompt: number; completion: number };

  mode: Mode;
  temperature: number;
  styleId: number | null;
  useTools: boolean;
  strictMode: boolean;
  sendEmail: boolean;

  rightOpen: boolean;
  rightTab: 'artifacts' | 'output';
  selectedArtifact: { key: string; version: number } | null;

  runs: AgentRun[];
  activeRunId: number | null;
  runDetail: RunDetail | null;
  runEvents: AgentEvent[];
  refiner: RefinerState;

  modal: ModalKind;
  editingProjectId: number | null;
  uploads: UploadList | null;
  uploadsLoading: boolean;
  toasts: Toast[];
  language: Lang;
  layoutMode: LayoutMode;
  mobileNavOpen: boolean;
  github: GitHubStatus | null;
  githubBusy: boolean;
  securityPrompt: SecurityPrompt | null;
  /** "GitHub'a yükle" penceresinde önceden seçilecek kaynak (upload:<id> | run:<id> | app). */
  githubPushSource: string | null;
  openGithubPush: (source?: string | null) => void;

  t: (key: string, params?: Record<string, string | number>) => string;
  setLanguage: (lang: Lang) => Promise<void>;
  setLayoutMode: (mode: LayoutMode) => void;
  setMobileNavOpen: (open: boolean) => void;
  refreshGithub: () => Promise<void>;
  testGithub: () => Promise<GitHubStatus | null>;
  askSecurity: (findings: SecretFinding[]) => Promise<SecurityAction | null>;

  init: () => Promise<void>;
  toast: (kind: Toast['kind'], text: string) => void;
  dismissToast: (id: number) => void;
  refreshChats: () => Promise<void>;
  refreshProjects: () => Promise<void>;
  refreshMcp: () => Promise<void>;

  setProjectFilter: (id: number | null) => void;
  newChat: () => Promise<number | null>;
  selectChat: (id: number) => Promise<void>;
  deleteChat: (id: number) => Promise<void>;
  renameChat: (id: number, title: string) => Promise<void>;
  setChatProject: (projectId: number | null) => Promise<void>;

  sendMessage: (content: string, attachments: PendingAttachment[]) => Promise<void>;
  editMessage: (messageId: number, content: string) => Promise<void>;
  regenerate: (assistantId: number) => Promise<void>;
  stopStreaming: () => void;
  switchBranch: (messageId: number, delta: number) => Promise<void>;

  setMode: (mode: Mode) => void;
  setTemperature: (t: number) => void;
  setStyle: (id: number | null) => Promise<void>;
  setUseTools: (v: boolean) => void;
  setStrictMode: (v: boolean) => void;
  setSendEmail: (v: boolean) => void;

  setRightOpen: (open: boolean) => void;
  setRightTab: (tab: 'artifacts' | 'output') => void;
  openArtifact: (key: string, version: number) => void;

  startAgent: (prompt: string) => Promise<void>;
  setRefinerAnswer: (id: string, answer: string) => void;
  submitRefiner: (skip: boolean) => Promise<void>;
  closeRefiner: () => void;
  startRun: (spec: string, name?: string, securityAction?: SecurityAction) => Promise<void>;
  startEditRun: (request: string, uploadId: string) => Promise<boolean>;
  selectRun: (id: number) => Promise<void>;
  refreshRunDetail: () => Promise<void>;
  pauseRun: () => Promise<void>;
  resumeRun: () => Promise<void>;
  cancelRun: () => Promise<void>;

  openModal: (modal: ModalKind, projectId?: number | null) => void;
  refreshUploads: () => Promise<void>;
  deleteUpload: (uploadId: string, quiet?: boolean) => Promise<boolean>;
  clearUploads: () => Promise<void>;
  saveSettings: (u: SettingsUpdate) => Promise<boolean>;
  createStyle: (s: { name: string; description: string; prompt: string }) => Promise<boolean>;
  deleteStyle: (id: number) => Promise<void>;
  saveProject: (id: number | null, p: { name: string; description: string; custom_instructions: string }) => Promise<Project | null>;
  deleteProject: (id: number) => Promise<void>;
  addMcp: (config: string) => Promise<boolean>;
  toggleMcp: (id: number, enabled: boolean) => Promise<void>;
  restartMcp: (id: number) => Promise<void>;
  deleteMcp: (id: number) => Promise<void>;
}

// ---------------------------------------------------------------------------
// Ağaç yardımcıları
// ---------------------------------------------------------------------------

/** Kökten verilen uca kadar olan mesaj yolunu döndürür. */
export function getPath(messages: Record<number, Message>, leafId: number | null): Message[] {
  const path: Message[] = [];
  let cur = leafId != null ? messages[leafId] : undefined;
  let guard = 0;
  while (cur && guard++ < 5000) {
    path.push(cur);
    cur = cur.parent_id != null ? messages[cur.parent_id] : undefined;
  }
  return path.reverse();
}

/** Aynı ebeveyne sahip kardeşleri (kendisi dahil) kimliğe göre sıralı döndürür. */
export function getSiblings(messages: Record<number, Message>, msg: Message): Message[] {
  return Object.values(messages)
    .filter((m) => m.parent_id === msg.parent_id && m.chat_id === msg.chat_id)
    .sort((a, b) => a.id - b.id);
}

/** Bir düğümün alt ağacındaki en güncel uç mesajı bulur. */
export function deepestLeaf(messages: Record<number, Message>, id: number): number {
  const children = new Map<number, Message[]>();
  for (const m of Object.values(messages)) {
    if (m.parent_id != null) {
      const list = children.get(m.parent_id) ?? [];
      list.push(m);
      children.set(m.parent_id, list);
    }
  }
  let cur = id;
  for (let i = 0; i < 5000; i++) {
    const kids = children.get(cur);
    if (!kids || !kids.length) break;
    cur = kids.reduce((a, b) => (a.id > b.id ? a : b)).id;
  }
  return cur;
}

/** Sohbetteki tüm artifact sürümlerini anahtara göre gruplar. */
export function collectArtifacts(messages: Record<number, Message>): Map<string, Artifact[]> {
  const map = new Map<string, Artifact[]>();
  for (const m of Object.values(messages).sort((a, b) => a.id - b.id)) {
    for (const a of m.artifacts ?? []) {
      const list = map.get(a.key) ?? [];
      if (!list.some((x) => x.version === a.version)) list.push(a);
      map.set(a.key, list);
    }
  }
  for (const list of map.values()) list.sort((a, b) => a.version - b.version);
  return map;
}

function errText(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return String(err);
}

let toastSeq = 1;
let runSource: EventSource | null = null;
let detailTimer: ReturnType<typeof setTimeout> | null = null;

const EMPTY_REFINER: RefinerState = { open: false, stage: 'loading', prompt: '', questions: [], answers: {}, error: null };
/** Refiner ön kontrolünde kullanıcı gizli bilgiyi onayladıysa ajan başlatılırken sunucuya iletilir. */
let pendingSecurityAction: SecurityAction | undefined;

function initialLang(): Lang {
  return readLocal(LANG_KEY) === 'en' ? 'en' : 'tr';
}
function initialLayout(): LayoutMode {
  const v = readLocal(LAYOUT_KEY);
  return v === 'desktop' || v === 'mobile' ? v : 'auto';
}

export const useStudioStore = create<StudioState>()((set, get) => {
  /** Ortak akış yürütücüsü: olayları işler, sonunda mesajı ağaca ekler. */
  const runStream = async (chatId: number, body: ChatStreamRequest, optimistic: Message | null): Promise<void> => {
    const controller = new AbortController();
    set({
      streaming: true, abort: controller, pendingUser: optimistic,
      draft: { parentId: body.regenerate_from ?? null, content: '', reasoning: '', toolCalls: [] },
    });
    try {
      await streamChat(chatId, body, (ev) => {
        const st = get();
        if (st.activeChatId !== chatId) return;
        switch (ev.event) {
          case 'user_message': {
            const msg = ev.data.message;
            set({ messages: { ...st.messages, [msg.id]: msg }, activeLeafId: msg.id, pendingUser: null });
            break;
          }
          case 'assistant_start':
            set({ draft: { ...(st.draft ?? { content: '', reasoning: '', toolCalls: [] }), parentId: ev.data.parent_id } });
            break;
          case 'token':
            if (st.draft) set({ draft: { ...st.draft, content: st.draft.content + ev.data.delta } });
            break;
          case 'reasoning':
            if (st.draft) set({ draft: { ...st.draft, reasoning: st.draft.reasoning + ev.data.delta } });
            break;
          case 'tool_call':
            if (st.draft) {
              set({ draft: { ...st.draft, toolCalls: [...st.draft.toolCalls, { ...ev.data, result: null, is_error: false }] } });
            }
            break;
          case 'tool_result':
            if (st.draft) {
              set({
                draft: {
                  ...st.draft,
                  toolCalls: st.draft.toolCalls.map((t) => (t.id === ev.data.id ? { ...t, result: ev.data.result, is_error: ev.data.is_error } : t)),
                },
              });
            }
            break;
          case 'usage':
            set({ contextTokens: ev.data.context_tokens, lastUsage: { prompt: ev.data.prompt_tokens, completion: ev.data.completion_tokens } });
            break;
          case 'error':
            get().toast('error', ev.data.message);
            break;
          case 'done': {
            const msg = ev.data.message;
            const next: Partial<StudioState> = { messages: { ...get().messages, [msg.id]: msg }, activeLeafId: msg.id, draft: null };
            if (msg.artifacts?.length) {
              const last = msg.artifacts[msg.artifacts.length - 1];
              next.selectedArtifact = { key: last.key, version: last.version };
              next.rightOpen = true;
              next.rightTab = 'artifacts';
            }
            set(next);
            break;
          }
        }
      }, controller.signal);
    } catch (err) {
      if (isSecretWarning(err)) {
        set({ streaming: false, abort: null, draft: null, pendingUser: null });
        const action = await get().askSecurity(err.findings);
        if (action) {
          await runStream(chatId, { ...body, security_action: action }, optimistic);
          return;
        }
        get().toast('info', get().t('security.cancelled'));
      } else {
        get().toast('error', errText(err));
      }
    } finally {
      set({ streaming: false, abort: null, draft: null, pendingUser: null });
      if (controller.signal.aborted) {
        // Durdurulan yanıt backend'de kısmi olarak kaydedilmiş olabilir: ağacı tazele.
        setTimeout(() => {
          if (get().activeChatId === chatId) void get().selectChat(chatId);
        }, 400);
      }
      void get().refreshChats();
    }
  };

  const ensureChat = async (): Promise<number | null> => {
    const st = get();
    if (st.activeChatId != null) return st.activeChatId;
    return st.newChat();
  };

  return {
    ready: false,
    authNeeded: false,
    backendOk: true,
    settings: null,
    styles: [],
    projects: [],
    chats: [],
    mcpServers: [],
    projectFilter: null,
    activeChatId: null,
    messages: {},
    activeLeafId: null,
    streaming: false,
    pendingUser: null,
    draft: null,
    abort: null,
    contextTokens: 0,
    lastUsage: { prompt: 0, completion: 0 },
    mode: 'chat',
    temperature: 0.6,
    styleId: null,
    useTools: true,
    strictMode: false,
    sendEmail: false,
    rightOpen: false,
    rightTab: 'artifacts',
    selectedArtifact: null,
    runs: [],
    activeRunId: null,
    runDetail: null,
    runEvents: [],
    refiner: EMPTY_REFINER,
    modal: null,
    editingProjectId: null,
    uploads: null,
    uploadsLoading: false,
    toasts: [],
    language: initialLang(),
    layoutMode: initialLayout(),
    mobileNavOpen: false,
    github: null,
    githubBusy: false,
    securityPrompt: null,
    githubPushSource: null,
    openGithubPush: (source = null) => set({ githubPushSource: source, modal: 'githubPush' }),

    t: (key, params) => translate(get().language, key, params),

    setLanguage: async (lang) => {
      writeLocal(LANG_KEY, lang);
      set({ language: lang });
      if (get().settings) {
        try {
          const settings = await api.saveSettings({ language: lang });
          set({ settings });
        } catch { /* yerel tercih yeterli */ }
      }
    },

    setLayoutMode: (layoutMode) => {
      writeLocal(LAYOUT_KEY, layoutMode);
      set({ layoutMode, mobileNavOpen: false });
    },
    setMobileNavOpen: (mobileNavOpen) => set({ mobileNavOpen }),

    refreshGithub: async () => {
      try {
        set({ github: await api.githubStatus() });
      } catch {
        set({ github: null });
      }
    },

    testGithub: async () => {
      set({ githubBusy: true });
      try {
        const status = await api.githubTest();
        set({ github: status });
        void get().refreshMcp();
        get().toast(status.connected ? 'success' : 'error', status.connected
          ? get().t('github.connectedAs', { user: status.user ?? 'GitHub' })
          : (status.message || get().t('github.disconnected')));
        return status;
      } catch (err) {
        get().toast('error', errText(err));
        return null;
      } finally {
        set({ githubBusy: false });
      }
    },

    askSecurity: (findings) => new Promise<SecurityAction | null>((resolve) => {
      set({
        securityPrompt: {
          findings,
          resolve: (action) => {
            set({ securityPrompt: null });
            resolve(action);
          },
        },
      });
    }),

    login: async (token) => {
      setAccessToken(token);
      try {
        const res = await api.authCheck();
        if (!res.authorized) {
          setAccessToken(null);
          return false;
        }
      } catch {
        return false;
      }
      set({ authNeeded: false, ready: false });
      await get().init();
      return true;
    },

    init: async () => {
      onUnauthorized(() => {
        if (!get().authNeeded) set({ authNeeded: true, ready: true });
      });
      try {
        const auth = await api.authCheck();
        if (auth.required && !auth.authorized) {
          if (auth.token_given) setAccessToken(null);
          // Giriş ekranı, bilgisayarda seçili arayüz dilinde gösterilir.
          const language: Lang = auth.language === 'en' ? 'en' : auth.language === 'tr' ? 'tr' : get().language;
          set({ authNeeded: true, ready: true, backendOk: true, language });
          return;
        }
      } catch { /* eski backend / bağlantı yok: aşağıdaki çağrılar hatayı gösterir */ }
      try {
        const [settings, styles, projects, chats, mcpServers, runs] = await Promise.all([
          api.getSettings(), api.listStyles(), api.listProjects(), api.listChats(), api.listMcp(), api.listRuns(),
        ]);
        const storedLang = readLocal(LANG_KEY);
        // Bilgisayarda seçili dil esas alınır (telefon da aynı dili kullanır); yerel kayıt yalnızca yedek.
        const language: Lang = settings.language === 'en' || settings.language === 'tr'
          ? settings.language : storedLang === 'en' ? 'en' : 'tr';
        writeLocal(LANG_KEY, language);
        set({
          settings, styles, projects, chats, mcpServers, runs, backendOk: true, ready: true, language,
          temperature: settings.temperature, strictMode: settings.strict_mode, sendEmail: settings.email_on_complete,
          styleId: styles.find((s) => s.name === 'Normal')?.id ?? null,
        });
        void get().refreshGithub();
        void get().refreshUploads();
        if (chats.length) await get().selectChat(chats[0].id);
        const active = runs.find((r) => !['completed', 'failed', 'cancelled'].includes(r.status));
        if (active) await get().selectRun(active.id);
        if (!settings.api_key_set) {
          if (!settings.setup_done) set({ modal: 'wizard' });
          else get().toast('info', get().t('toast.needKey'));
        }
      } catch (err) {
        if (get().authNeeded) return;
        set({ backendOk: false, ready: true });
        get().toast('error', errText(err));
      }
    },

    toast: (kind, text) => {
      const id = toastSeq++;
      set({ toasts: [...get().toasts, { id, kind, text }].slice(-4) });
      setTimeout(() => get().dismissToast(id), kind === 'error' ? 7000 : 4000);
    },
    dismissToast: (id) => set({ toasts: get().toasts.filter((t) => t.id !== id) }),

    refreshChats: async () => {
      try { set({ chats: await api.listChats() }); } catch { /* sessiz */ }
    },
    refreshProjects: async () => {
      try { set({ projects: await api.listProjects() }); } catch { /* sessiz */ }
    },
    refreshMcp: async () => {
      try { set({ mcpServers: await api.listMcp() }); } catch { /* sessiz */ }
    },

    setProjectFilter: (id) => set({ projectFilter: id }),

    newChat: async () => {
      try {
        const st = get();
        const chat = await api.createChat({ project_id: st.projectFilter, style_id: st.styleId });
        set({ chats: [chat, ...st.chats], activeChatId: chat.id, messages: {}, activeLeafId: null, contextTokens: 0, selectedArtifact: null });
        return chat.id;
      } catch (err) {
        get().toast('error', errText(err));
        return null;
      }
    },

    selectChat: async (id) => {
      if (get().streaming && get().activeChatId !== id) get().stopStreaming();
      try {
        const { chat, messages } = await api.getMessages(id);
        const map: Record<number, Message> = {};
        for (const m of messages) map[m.id] = m;
        const leaf = chat.active_leaf_id && map[chat.active_leaf_id]
          ? chat.active_leaf_id
          : messages.length ? deepestLeaf(map, messages[0].id) : null;
        const arts = collectArtifacts(map);
        const lastKey = [...arts.keys()].pop();
        const lastList = lastKey ? arts.get(lastKey) : undefined;
        set({
          activeChatId: id, messages: map, activeLeafId: leaf, contextTokens: 0,
          styleId: chat.style_id ?? get().styleId,
          selectedArtifact: lastKey && lastList ? { key: lastKey, version: lastList[lastList.length - 1].version } : null,
        });
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    deleteChat: async (id) => {
      try {
        await api.deleteChat(id);
        const chats = get().chats.filter((c) => c.id !== id);
        set({ chats });
        if (get().activeChatId === id) {
          set({ activeChatId: null, messages: {}, activeLeafId: null, selectedArtifact: null });
          if (chats.length) await get().selectChat(chats[0].id);
        }
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    renameChat: async (id, title) => {
      try {
        const chat = await api.updateChat(id, { title });
        set({ chats: get().chats.map((c) => (c.id === id ? chat : c)) });
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    setChatProject: async (projectId) => {
      const id = get().activeChatId;
      if (id == null) return;
      try {
        const chat = await api.updateChat(id, { project_id: projectId });
        set({ chats: get().chats.map((c) => (c.id === id ? chat : c)) });
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    sendMessage: async (content, attachments) => {
      if (get().streaming) return;
      const chatId = await ensureChat();
      if (chatId == null) return;
      const st = get();
      const optimistic: Message = {
        id: -Date.now(), chat_id: chatId, parent_id: st.activeLeafId, role: 'user',
        content: content + (attachments.length ? '\n\n' + attachments.map((a) => `📎 ${a.name}`).join('\n') : ''),
        reasoning: '', tool_calls: [], artifacts: [], model: '', prompt_tokens: 0, completion_tokens: 0,
        created_at: new Date().toISOString(),
      };
      await runStream(chatId, {
        content, parent_id: st.activeLeafId, temperature: st.temperature, style_id: st.styleId, use_tools: st.useTools,
        upload_ids: attachments.map((a) => a.upload_id),
      }, optimistic);
    },

    editMessage: async (messageId, content) => {
      const st = get();
      const msg = st.messages[messageId];
      if (!msg || st.streaming || st.activeChatId == null) return;
      const optimistic: Message = { ...msg, id: -Date.now(), content };
      // Düzenleme: aynı ebeveynle yeni kardeş dal; eski yanıt silinmez.
      set({ activeLeafId: msg.parent_id });
      await runStream(st.activeChatId, {
        content, parent_id: msg.parent_id, temperature: st.temperature, style_id: st.styleId, use_tools: st.useTools,
      }, optimistic);
    },

    regenerate: async (assistantId) => {
      const st = get();
      const msg = st.messages[assistantId];
      if (!msg || msg.parent_id == null || st.streaming || st.activeChatId == null) return;
      set({ activeLeafId: msg.parent_id });
      await runStream(st.activeChatId, {
        content: '', parent_id: msg.parent_id, regenerate_from: msg.parent_id, temperature: st.temperature,
        style_id: st.styleId, use_tools: st.useTools,
      }, null);
    },

    stopStreaming: () => {
      get().abort?.abort();
    },

    switchBranch: async (messageId, delta) => {
      const st = get();
      const msg = st.messages[messageId];
      if (!msg || st.streaming) return;
      const siblings = getSiblings(st.messages, msg);
      const idx = siblings.findIndex((m) => m.id === messageId);
      const target = siblings[idx + delta];
      if (!target) return;
      const leaf = deepestLeaf(st.messages, target.id);
      set({ activeLeafId: leaf });
      if (st.activeChatId != null) {
        try { await api.updateChat(st.activeChatId, { active_leaf_id: leaf }); } catch { /* yerel durum yeterli */ }
      }
    },

    setMode: (mode) => set({ mode }),
    setTemperature: (temperature) => set({ temperature }),
    setStyle: async (id) => {
      set({ styleId: id });
      const chatId = get().activeChatId;
      if (chatId != null) {
        try { await api.updateChat(chatId, { style_id: id }); } catch { /* yok say */ }
      }
    },
    setUseTools: (useTools) => set({ useTools }),
    setStrictMode: (strictMode) => set({ strictMode }),
    setSendEmail: (sendEmail) => set({ sendEmail }),

    setRightOpen: (rightOpen) => set({ rightOpen }),
    setRightTab: (rightTab) => set({ rightTab, rightOpen: true }),
    openArtifact: (key, version) => set({ selectedArtifact: { key, version }, rightOpen: true, rightTab: 'artifacts' }),

    startAgent: async (prompt) => {
      pendingSecurityAction = undefined;
      try {
        const scan = await api.securityScan(prompt);
        if (scan.blocking) {
          const action = await get().askSecurity(scan.findings);
          if (!action) {
            get().toast('info', get().t('security.cancelled'));
            return;
          }
          if (action === 'redact') prompt = scan.sanitized;
          pendingSecurityAction = action;
        }
      } catch { /* tarama başarısızsa sunucu tarafı denetim yine çalışır */ }
      set({ refiner: { ...EMPTY_REFINER, open: true, stage: 'loading', prompt } });
      try {
        const res = await api.refineQuestions(prompt);
        if (!get().refiner.open) return;
        if (res.needs_clarification && res.questions.length) {
          set({ refiner: { ...get().refiner, stage: 'questions', questions: res.questions } });
        } else {
          await get().submitRefiner(true);
        }
      } catch (err) {
        set({ refiner: { ...get().refiner, stage: 'questions', questions: [], error: errText(err) } });
      }
    },

    setRefinerAnswer: (id, answer) => set({ refiner: { ...get().refiner, answers: { ...get().refiner.answers, [id]: answer } } }),

    submitRefiner: async (skip) => {
      const r = get().refiner;
      set({ refiner: { ...r, stage: 'spec', error: null } });
      try {
        const answers = r.questions.map((q) => ({ question: q.question, answer: r.answers[q.id] ?? '' }));
        const { spec } = await api.refineSpec(r.prompt, answers, skip);
        if (!get().refiner.open) return;
        set({ refiner: { ...get().refiner, stage: 'starting' } });
        await get().startRun(spec, r.prompt.slice(0, 40));
        set({ refiner: EMPTY_REFINER });
      } catch (err) {
        set({ refiner: { ...get().refiner, stage: 'questions', error: errText(err) } });
      }
    },

    closeRefiner: () => set({ refiner: EMPTY_REFINER }),

    startRun: async (spec, name, securityAction) => {
      const st = get();
      const chatId = st.activeChatId ?? (await get().newChat());
      const run = await api.startRun({
        prompt: spec, name, chat_id: chatId, strict_mode: st.strictMode, send_email: st.sendEmail,
        security_action: securityAction ?? pendingSecurityAction,
      });
      pendingSecurityAction = undefined;
      set({ runs: [run, ...get().runs] });
      // Sunucu sohbete çalıştırmanın istek mesajını ekledi; bitince özet cevabı da eklenecek.
      if (chatId != null) await get().selectChat(chatId);
      void get().refreshChats();
      await get().selectRun(run.id);
      get().toast('success', get().t('toast.runStarted'));
    },

    startEditRun: async (request, uploadId) => {
      const st = get();
      try {
        const chatId = st.activeChatId ?? (await get().newChat());
        const body = {
          prompt: request, name: '', chat_id: chatId, strict_mode: st.strictMode, send_email: st.sendEmail, base_upload_id: uploadId,
        };
        let run: AgentRun;
        try {
          run = await api.startRun(body);
        } catch (err) {
          if (!isSecretWarning(err)) throw err;
          const action = await get().askSecurity(err.findings);
          if (!action) {
            get().toast('info', get().t('security.cancelled'));
            return false;
          }
          run = await api.startRun({ ...body, security_action: action });
        }
        set({ runs: [run, ...get().runs] });
        if (chatId != null) await get().selectChat(chatId);
        await get().selectRun(run.id);
        void get().refreshChats();
        get().toast('success', get().t('toast.editStarted'));
        return true;
      } catch (err) {
        get().toast('error', `Güncelleme başlatılamadı: ${errText(err)}`);
        return false;
      }
    },

    selectRun: async (id) => {
      runSource?.close();
      runSource = null;
      set({ activeRunId: id, runEvents: [], rightOpen: true, rightTab: 'output' });
      await get().refreshRunDetail();
      const wasActive = !['completed', 'failed', 'cancelled'].includes(get().runDetail?.run.status ?? 'completed');
      const es = new EventSource(withToken(`/api/agent/runs/${id}/events`));
      runSource = es;
      const scheduleDetail = () => {
        if (detailTimer) clearTimeout(detailTimer);
        detailTimer = setTimeout(() => void get().refreshRunDetail(), 350);
      };
      const upsertRun = (run: AgentRun) => {
        const runs = get().runs.some((r) => r.id === run.id) ? get().runs.map((r) => (r.id === run.id ? run : r)) : [run, ...get().runs];
        const detail = get().runDetail;
        set({ runs, runDetail: detail && detail.run.id === run.id ? { ...detail, run } : detail });
      };
      es.addEventListener('run', (e) => {
        if (get().activeRunId === id) upsertRun(JSON.parse((e as MessageEvent).data));
      });
      es.addEventListener('plan', () => scheduleDetail());
      es.addEventListener('event', (e) => {
        if (get().activeRunId !== id) return;
        const ev: AgentEvent = JSON.parse((e as MessageEvent).data);
        if (get().runEvents.some((x) => x.id === ev.id)) return;
        set({ runEvents: [...get().runEvents, ev].slice(-1500) });
        if (ev.kind === 'file' || ev.kind === 'patch' || ev.kind === 'rewrite' || ev.kind === 'plan') scheduleDetail();
      });
      es.addEventListener('end', (e) => {
        es.close();
        if (runSource === es) runSource = null;
        if (get().activeRunId !== id) return;
        const run: AgentRun = JSON.parse((e as MessageEvent).data);
        upsertRun(run);
        void get().refreshRunDetail();
        // Güncelleme bitince sohbete yazılan özet cevabı göster.
        if (wasActive && run.chat_id != null && run.chat_id === get().activeChatId && !get().streaming) {
          void get().selectChat(run.chat_id);
        }
        if (wasActive) {
          get().toast(run.status === 'completed' ? 'success' : 'error',
            run.status === 'completed' ? `${run.name}: tamamlandı, indirmeye hazır.` : `${run.name}: ${run.error ?? run.status}`);
        }
      });
      es.onerror = () => {
        // Tarayıcı EventSource'u kendisi yeniden bağlar; bitmiş çalıştırmada kapat.
        const run = get().runDetail?.run;
        if (run && ['completed', 'failed', 'cancelled'].includes(run.status)) es.close();
      };
    },

    refreshRunDetail: async () => {
      const id = get().activeRunId;
      if (id == null) return;
      try {
        const detail = await api.getRun(id);
        if (get().activeRunId === id) set({ runDetail: detail });
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    pauseRun: async () => {
      const id = get().activeRunId;
      if (id == null) return;
      try { await api.pauseRun(id); } catch (err) { get().toast('error', errText(err)); }
    },
    resumeRun: async () => {
      const id = get().activeRunId;
      if (id == null) return;
      try { await api.resumeRun(id); } catch (err) { get().toast('error', errText(err)); }
    },
    cancelRun: async () => {
      const id = get().activeRunId;
      if (id == null) return;
      try { await api.cancelRun(id); } catch (err) { get().toast('error', errText(err)); }
    },

    openModal: (modal, projectId = null) => {
      set({ modal, editingProjectId: projectId });
      if (modal === 'disk') void get().refreshUploads();
    },

    refreshUploads: async () => {
      set({ uploadsLoading: true });
      try {
        set({ uploads: await api.listUploads() });
      } catch (err) {
        get().toast('error', errText(err));
      } finally {
        set({ uploadsLoading: false });
      }
    },

    deleteUpload: async (uploadId, quiet = false) => {
      try {
        const res = await api.deleteUpload(uploadId);
        if (!quiet) get().toast('success', `Silindi · ${formatBytes(res.freed_bytes)} boşaltıldı.`);
        await get().refreshUploads();
        return true;
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          await get().refreshUploads();
          return true;
        }
        get().toast('error', `Silinemedi: ${errText(err)}`);
        return false;
      }
    },

    clearUploads: async () => {
      try {
        const res = await api.clearUploads();
        get().toast('success', `${res.deleted} yükleme silindi · ${formatBytes(res.freed_bytes)} boşaltıldı.`);
        await get().refreshUploads();
      } catch (err) {
        get().toast('error', `Temizlenemedi: ${errText(err)}`);
      }
    },

    saveSettings: async (u) => {
      try {
        const settings = await api.saveSettings(u);
        set({ settings, temperature: settings.temperature });
        if (u.github_token !== undefined || u.clear_github_token) void get().refreshGithub();
        get().toast('success', get().t('toast.settingsSaved'));
        return true;
      } catch (err) {
        get().toast('error', errText(err));
        return false;
      }
    },

    createStyle: async (s) => {
      try {
        const style = await api.createStyle(s);
        set({ styles: [...get().styles, style] });
        await get().setStyle(style.id);
        return true;
      } catch (err) {
        get().toast('error', errText(err));
        return false;
      }
    },

    deleteStyle: async (id) => {
      try {
        await api.deleteStyle(id);
        const styles = get().styles.filter((s) => s.id !== id);
        set({ styles });
        if (get().styleId === id) await get().setStyle(styles[0]?.id ?? null);
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    saveProject: async (id, p) => {
      try {
        const project = id == null ? await api.createProject(p) : await api.updateProject(id, p);
        await get().refreshProjects();
        get().toast('success', id == null ? 'Proje oluşturuldu.' : 'Proje güncellendi.');
        return project;
      } catch (err) {
        get().toast('error', errText(err));
        return null;
      }
    },

    deleteProject: async (id) => {
      try {
        await api.deleteProject(id);
        set({ projectFilter: get().projectFilter === id ? null : get().projectFilter, modal: null });
        await Promise.all([get().refreshProjects(), get().refreshChats()]);
      } catch (err) {
        get().toast('error', errText(err));
      }
    },

    addMcp: async (config) => {
      try {
        const added = await api.addMcp(config);
        await get().refreshMcp();
        const failed = added.filter((s) => s.status === 'error');
        if (failed.length) get().toast('error', `${failed.map((s) => s.name).join(', ')} başlatılamadı: ${failed[0].error ?? ''}`);
        else get().toast('success', `${added.length} MCP sunucusu bağlandı.`);
        return true;
      } catch (err) {
        get().toast('error', errText(err));
        return false;
      }
    },
    toggleMcp: async (id, enabled) => {
      try {
        const server = await api.toggleMcp(id, enabled);
        set({ mcpServers: get().mcpServers.map((s) => (s.id === id ? server : s)) });
        if (server.status === 'error') get().toast('error', server.error ?? 'Sunucu başlatılamadı.');
      } catch (err) {
        get().toast('error', errText(err));
      }
    },
    restartMcp: async (id) => {
      try {
        const server = await api.restartMcp(id);
        set({ mcpServers: get().mcpServers.map((s) => (s.id === id ? server : s)) });
      } catch (err) {
        get().toast('error', errText(err));
      }
    },
    deleteMcp: async (id) => {
      try {
        await api.deleteMcp(id);
        set({ mcpServers: get().mcpServers.filter((s) => s.id !== id) });
      } catch (err) {
        get().toast('error', errText(err));
      }
    },
  };
});

export default useStudioStore;
