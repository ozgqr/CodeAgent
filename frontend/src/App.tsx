// FILE: frontend/src/App.tsx
import { useEffect, useRef, useState } from 'react';
import clsx from 'clsx';
import {
  AlertTriangle, Check, CheckCircle2, Folder, FolderPlus, Info, Loader2, MessageSquarePlus, PanelLeftClose,
  PanelLeftOpen, Pencil, Plug, Settings2, Sparkles, Trash2, X, XCircle, Bot, HardDrive, Github,
} from 'lucide-react';
import { ChatArea } from '@/components/ChatArea';
import { ModeAndAgentBar, PromptRefinerModal, StyleModal } from '@/components/ModeAndAgentBar';
import { RightPanel } from '@/components/RightPanel';
import { ProjectAndSettingsModals } from '@/components/ProjectAndSettingsModals';
import { DiskManagerModal } from '@/components/DiskManagerModal';
import { SetupWizard } from '@/components/SetupWizard';
import { SecurityModal } from '@/components/SecurityModal';
import { LoginGate } from '@/components/LoginGate';
import { GitHubPushModal } from '@/components/GitHubPushModal';
import { GitHubDot, MobileDrawer, MobileHeader, MobileRightSheet, useIsMobile } from '@/components/mobile/MobileLayout';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';
import { formatBytes, type Chat } from '@/lib/api';

function ChatRow({ chat, active }: { chat: Chat; active: boolean }) {
  const { selectChat, deleteChat, renameChat } = useStudioStore();
  const { t } = useI18n();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(chat.title);
  if (editing) {
    return (
      <form className="flex items-center gap-1 px-1" onSubmit={(e) => { e.preventDefault(); setEditing(false); if (title.trim()) void renameChat(chat.id, title.trim()); }}>
        <input className="input py-1 text-sm" value={title} autoFocus onChange={(e) => setTitle(e.target.value)} onBlur={() => setEditing(false)} />
        <button type="submit" className="icon-btn"><Check size={13} /></button>
      </form>
    );
  }
  return (
    <div className={clsx('group flex items-center rounded-lg transition-colors', active ? 'bg-white/[0.08]' : 'hover:bg-white/[0.04]')}>
      <button onClick={() => void selectChat(chat.id)} className={clsx('min-w-0 flex-1 truncate px-2.5 py-1.5 text-left text-sm', active ? 'text-sand-50' : 'text-sand-300')}>
        {chat.title}
      </button>
      <div className="hidden shrink-0 items-center pr-1 group-hover:flex">
        <button className="icon-btn h-6 w-6" onClick={() => { setTitle(chat.title); setEditing(true); }} title={t('sidebar.rename')}><Pencil size={12} /></button>
        <button className="icon-btn h-6 w-6" onClick={() => { if (confirm(t('sidebar.confirmDeleteChat'))) void deleteChat(chat.id); }} title={t('common.delete')}><Trash2 size={12} /></button>
      </div>
    </div>
  );
}

function Sidebar({ onCollapse, mobile }: { onCollapse: () => void; mobile?: boolean }) {
  const { chats, projects, projectFilter, setProjectFilter, activeChatId, newChat, openModal, mcpServers, settings, backendOk, runs, selectRun, uploads, github } = useStudioStore();
  const { t } = useI18n();
  const visibleChats = projectFilter == null ? chats : chats.filter((c) => c.project_id === projectFilter);
  const running = mcpServers.filter((s) => s.status === 'running').length;
  return (
    <aside className={clsx('flex h-full shrink-0 flex-col border-r border-white/[0.06] bg-ink-900/95 backdrop-blur-xl', mobile ? 'w-full' : 'w-72 bg-ink-900/60')}>
      <div className="flex items-center gap-2 px-4 pb-2 pt-4">
        <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-clay-500/20 text-clay-400"><Sparkles size={17} /></div>
        <div className="font-serif text-lg text-sand-50">CodeAgent</div>
        {!mobile && <button className="icon-btn ml-auto" onClick={onCollapse} title={t('sidebar.collapse')}><PanelLeftClose size={16} /></button>}
      </div>
      <div className="px-3 py-2">
        <button className="btn w-full justify-start border border-clay-500/30 bg-clay-500/10 text-clay-100 hover:bg-clay-500/20" onClick={() => { void newChat(); if (mobile) onCollapse(); }}>
          <MessageSquarePlus size={15} /> {t('sidebar.newChat')}
        </button>
      </div>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-3 pb-3">
        <section>
          <div className="mb-1 flex items-center justify-between px-1">
            <span className="text-[11px] font-medium uppercase tracking-wider text-sand-500">{t('sidebar.projects')}</span>
            <button className="icon-btn h-6 w-6" title={t('sidebar.newProject')} onClick={() => openModal('project', null)}><FolderPlus size={13} /></button>
          </div>
          <button onClick={() => setProjectFilter(null)}
            className={clsx('flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm', projectFilter == null ? 'bg-white/[0.08] text-sand-50' : 'text-sand-400 hover:bg-white/[0.04]')}>
            <Folder size={14} /> {t('sidebar.allChats')}
          </button>
          {projects.map((p) => (
            <div key={p.id} className={clsx('group flex items-center rounded-lg', projectFilter === p.id ? 'bg-white/[0.08]' : 'hover:bg-white/[0.04]')}>
              <button onClick={() => setProjectFilter(p.id)} className={clsx('flex min-w-0 flex-1 items-center gap-2 px-2.5 py-1.5 text-left text-sm', projectFilter === p.id ? 'text-sand-50' : 'text-sand-300')}>
                <Folder size={14} className="shrink-0 text-clay-400" />
                <span className="truncate">{p.name}</span>
                {p.file_count > 0 && <span className="ml-auto shrink-0 text-[10px] text-sand-500">{t('sidebar.fileCount', { n: p.file_count })}</span>}
              </button>
              <button className="icon-btn mr-1 hidden h-6 w-6 group-hover:flex" title={t('sidebar.editProject')} onClick={() => openModal('project', p.id)}><Settings2 size={12} /></button>
            </div>
          ))}
        </section>
        <section>
          <div className="mb-1 px-1 text-[11px] font-medium uppercase tracking-wider text-sand-500">
            {t('sidebar.chats')}{projectFilter != null && ` · ${projects.find((p) => p.id === projectFilter)?.name ?? ''}`}
          </div>
          <div className="space-y-0.5">
            {visibleChats.map((c) => <ChatRow key={c.id} chat={c} active={c.id === activeChatId} />)}
            {!visibleChats.length && <div className="px-2 py-2 text-xs text-sand-500">{t('sidebar.noChats')}</div>}
          </div>
        </section>
        {runs.length > 0 && (
          <section>
            <div className="mb-1 px-1 text-[11px] font-medium uppercase tracking-wider text-sand-500">{t('sidebar.runs')}</div>
            {runs.slice(0, 8).map((r) => (
              <button key={r.id} onClick={() => void selectRun(r.id)} className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm text-sand-300 hover:bg-white/[0.04]">
                <Bot size={13} className={clsx('shrink-0', r.status === 'completed' ? 'text-emerald-400' : r.status === 'failed' ? 'text-red-400' : 'text-sky-300')} />
                <span className="truncate">{r.name}</span>
                <span className="ml-auto shrink-0 text-[10px] text-sand-500">{r.status === 'completed' ? '✓' : `%${Math.round(r.progress)}`}</span>
              </button>
            ))}
          </section>
        )}
      </div>
      <div className="space-y-0.5 border-t border-white/[0.06] p-3">
        <button className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm text-sand-300 hover:bg-white/[0.05]" onClick={() => openModal('mcp')}>
          <Plug size={15} /> {t('sidebar.connectors')}
          {mcpServers.length > 0 && <span className="ml-auto text-[11px] text-sand-500">{t('sidebar.activeCount', { n: running, total: mcpServers.length })}</span>}
        </button>
        <button className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm text-sand-300 hover:bg-white/[0.05]" onClick={() => openModal('settings')}>
          <Github size={15} className="shrink-0" /> <span className="min-w-0 truncate">GitHub</span>
          <span className="ml-auto flex items-center gap-1.5 text-[11px] text-sand-500">
            {github?.connected ? (github.user ?? t('github.connected')) : github?.token_set ? t('github.disconnected') : t('github.notSet')}
            <GitHubDot />
          </span>
        </button>
        <button className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm text-sand-300 hover:bg-white/[0.05]" onClick={() => openModal('disk')}>
          <HardDrive size={15} className="shrink-0" /> <span className="min-w-0 truncate whitespace-nowrap">{t('sidebar.disk')}</span>
          {uploads && uploads.count > 0 && <span className="ml-auto shrink-0 whitespace-nowrap text-[11px] tabular-nums text-sand-500">{formatBytes(uploads.total_size)}</span>}
        </button>
        <button className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm text-sand-300 hover:bg-white/[0.05]" onClick={() => openModal('settings')}>
          <Settings2 size={15} /> {t('sidebar.settings')}
          {settings && !settings.api_key_set && <span className="ml-auto h-2 w-2 rounded-full bg-amber-400" title={t('sidebar.noKey')} />}
        </button>
        <div className="flex items-center gap-1.5 px-2.5 pt-1 text-[11px] text-sand-500">
          <span className={clsx('h-1.5 w-1.5 rounded-full', backendOk ? 'bg-emerald-400' : 'bg-red-400')} />
          {backendOk ? `${t('sidebar.localServer')} · ${settings?.model ?? ''}` : t('sidebar.noBackend')}
        </div>
      </div>
    </aside>
  );
}

function ChatProjectBadge() {
  const { activeChatId, chats, projects, setChatProject } = useStudioStore();
  const { t } = useI18n();
  const chat = chats.find((c) => c.id === activeChatId);
  if (!chat || !projects.length) return null;
  return (
    <div className="flex items-center justify-center gap-2 pt-2 text-xs text-sand-400">
      <Folder size={12} className="text-clay-400" />
      <select className="cursor-pointer bg-transparent text-sand-300 outline-none" value={chat.project_id ?? ''}
        onChange={(e) => void setChatProject(e.target.value ? Number(e.target.value) : null)} title={t('sidebar.chatProjectHint')}>
        <option value="">{t('sidebar.noProject')}</option>
        {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      </select>
    </div>
  );
}

function Toasts() {
  const { toasts, dismissToast } = useStudioStore();
  return (
    <div className="pointer-events-none fixed right-4 top-4 z-[60] flex w-96 max-w-[calc(100vw-2rem)] flex-col gap-2">
      {toasts.map((t) => (
        <div key={t.id} className="glass-strong pointer-events-auto flex items-start gap-2.5 rounded-xl px-3.5 py-3 text-sm animate-fade-in">
          {t.kind === 'error' ? <XCircle size={16} className="mt-0.5 shrink-0 text-red-400" /> : t.kind === 'success'
            ? <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-emerald-400" /> : <Info size={16} className="mt-0.5 shrink-0 text-sky-300" />}
          <span className="flex-1 break-words text-sand-100">{t.text}</span>
          <button className="text-sand-500 hover:text-sand-100" onClick={() => dismissToast(t.id)}><X size={14} /></button>
        </div>
      ))}
    </div>
  );
}

export default function App() {
  const { init, ready, backendOk, rightOpen, mobileNavOpen, setMobileNavOpen, activeChatId, modal, language, authNeeded } = useStudioStore();
  const { t } = useI18n();
  const mobile = useIsMobile();
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightWidth, setRightWidth] = useState(() => Math.round(Math.min(720, Math.max(380, window.innerWidth * 0.36))));
  const dragging = useRef(false);

  useEffect(() => { void init(); }, [init]);
  useEffect(() => { document.documentElement.lang = language; }, [language]);
  // Mobilde sohbet seçilince veya bir pencere açılınca çekmece kapanır.
  useEffect(() => { if (mobileNavOpen) setMobileNavOpen(false); }, [activeChatId, modal]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const move = (e: MouseEvent) => {
      if (!dragging.current) return;
      setRightWidth(Math.min(Math.max(320, window.innerWidth - e.clientX - 12), window.innerWidth * 0.7));
    };
    const up = () => { dragging.current = false; document.body.style.cursor = ''; document.body.style.userSelect = ''; };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
  }, []);

  if (!ready) {
    return <div className="flex h-full items-center justify-center text-sand-400"><Loader2 className="mr-2 animate-spin" /> {t('common.loading')}</div>;
  }
  if (authNeeded) return <><LoginGate /><Toasts /></>;
  const backendWarning = !backendOk && (
    <div className="mx-4 mt-3 flex items-center gap-2 rounded-xl border border-red-400/20 bg-red-400/10 px-3 py-2 text-sm text-red-200">
      <AlertTriangle size={15} className="shrink-0" /> {t('app.backendDown')} <code className="font-mono text-xs">uvicorn backend.main:app --port 8000</code>
    </div>
  );
  const modals = (
    <>
      <ProjectAndSettingsModals />
      <DiskManagerModal />
      <StyleModal />
      <PromptRefinerModal />
      <SetupWizard />
      <SecurityModal />
      <GitHubPushModal />
      <Toasts />
    </>
  );

  if (mobile) {
    return (
      <div className="mobile-ui flex h-full flex-col overflow-hidden">
        <MobileHeader />
        <div className="overflow-x-auto border-b border-white/[0.04]"><div className="min-w-max"><ModeAndAgentBar compact /></div></div>
        {backendWarning}
        <ChatProjectBadge />
        <ChatArea />
        <MobileDrawer><Sidebar mobile onCollapse={() => setMobileNavOpen(false)} /></MobileDrawer>
        <MobileRightSheet><RightPanel /></MobileRightSheet>
        {modals}
      </div>
    );
  }
  return (
    <div className="flex h-full overflow-hidden">
      {leftOpen && <Sidebar onCollapse={() => setLeftOpen(false)} />}
      <main className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center">
          {!leftOpen && <button className="icon-btn ml-3" onClick={() => setLeftOpen(true)} title={t('sidebar.expand')}><PanelLeftOpen size={16} /></button>}
          <div className="min-w-0 flex-1"><ModeAndAgentBar /></div>
        </div>
        {backendWarning}
        <ChatProjectBadge />
        <ChatArea />
      </main>
      {rightOpen && (
        <>
          <div className="w-1.5 cursor-col-resize hover:bg-clay-500/30" onMouseDown={() => { dragging.current = true; document.body.style.cursor = 'col-resize'; document.body.style.userSelect = 'none'; }} />
          <div className="h-full shrink-0 py-3 pr-3" style={{ width: rightWidth }}><RightPanel /></div>
        </>
      )}
      {modals}
    </div>
  );
}
