// FILE: frontend/src/components/ModeAndAgentBar.tsx
import { useEffect, useMemo, useRef, useState } from 'react';
import clsx from 'clsx';
import {
  Bot, Check, ChevronDown, Download, Feather, Loader2, Mail, MessageSquare, Pause, Play, Plus, ShieldCheck,
  Square, Thermometer, Trash2, Wand2, Wrench, X, PanelRight, Github, RefreshCw,
} from 'lucide-react';
import { api, estimateTokens } from '@/lib/api';
import { getPath, useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';

const ACTIVE = ['queued', 'planning', 'generating', 'validating', 'packaging', 'paused'];
/** Çalıştırma durumunun çevirisi (`status.<durum>`). */
function useStatusLabel(): (status: string) => string {
  const { t } = useI18n();
  return (status: string) => t(`status.${status}`);
}

function useClickOutside(onOutside: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onOutside();
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [onOutside]);
  return ref;
}

function Toggle({ checked, onChange, label, icon, title }: {
  checked: boolean; onChange: (v: boolean) => void; label: string; icon: React.ReactNode; title?: string;
}) {
  return (
    <button
      title={title}
      onClick={() => onChange(!checked)}
      className={clsx('flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors',
        checked ? 'border-emerald-400/30 bg-emerald-400/10 text-emerald-200' : 'border-white/10 text-sand-400 hover:text-sand-200')}
    >
      {icon}
      {label}
      <span className={clsx('ml-0.5 inline-flex h-3.5 w-6 items-center rounded-full p-0.5 transition-colors', checked ? 'bg-emerald-500' : 'bg-white/15')}>
        <span className={clsx('h-2.5 w-2.5 rounded-full bg-white transition-transform', checked && 'translate-x-2.5')} />
      </span>
    </button>
  );
}

/** Üst çubuktaki kompakt GitHub bağlantı göstergesi + "Yeniden bağlan / Test" düğmesi. */
function GitHubIndicator() {
  const { github, githubBusy, testGithub, openModal } = useStudioStore();
  const { t } = useI18n();
  const state = !github?.token_set ? 'none' : github.connected ? 'ok' : 'bad';
  const label = state === 'ok' ? t('github.connected') : state === 'bad' ? t('github.disconnected') : t('github.notSet');
  return (
    <div className="flex items-center rounded-lg border border-white/10 text-xs">
      <button className="flex items-center gap-1.5 px-2.5 py-1 text-sand-300 hover:text-sand-100" onClick={() => openModal('settings')}
        title={github?.message || label}>
        <Github size={13} />
        <span className={clsx('h-2 w-2 rounded-full', state === 'ok' ? 'bg-emerald-400' : state === 'bad' ? 'bg-red-400' : 'bg-sand-600')} />
        <span className="hidden sm:inline">{label}</span>
      </button>
      {github?.token_set && (
        <button className="border-l border-white/10 px-1.5 py-1 text-sand-400 hover:text-sand-100 disabled:opacity-40" disabled={githubBusy}
          onClick={() => void testGithub()} title={t('github.reconnect')} aria-label={t('github.reconnect')}>
          <RefreshCw size={12} className={clsx(githubBusy && 'animate-spin')} />
        </button>
      )}
    </div>
  );
}

function StyleSelector() {
  const { styles, styleId, setStyle, openModal } = useStudioStore();
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const ref = useClickOutside(() => setOpen(false));
  const current = styles.find((s) => s.id === styleId);
  return (
    <div ref={ref} className="relative">
      <button onClick={() => setOpen(!open)} className="flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1 text-xs text-sand-200 hover:bg-white/[0.05]">
        <Feather size={13} className="text-clay-400" />
        {current?.name ?? t('bar.noStyle')}
        <ChevronDown size={12} className="text-sand-500" />
      </button>
      {open && (
        <div className="glass-strong absolute left-0 top-full z-30 mt-1.5 w-64 rounded-xl p-1.5 animate-fade-in">
          <div className="px-2 py-1 text-[11px] uppercase tracking-wide text-sand-500">{t('bar.writingStyle')}</div>
          {styles.map((s) => (
            <button key={s.id} onClick={() => { void setStyle(s.id); setOpen(false); }}
              className="flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-white/[0.06]">
              <Check size={14} className={clsx('mt-0.5 shrink-0', s.id === styleId ? 'text-clay-400' : 'text-transparent')} />
              <div className="min-w-0">
                <div className="text-sm text-sand-100">{s.name}{!s.is_builtin && <span className="ml-1.5 text-[10px] text-sand-500">{t('bar.custom')}</span>}</div>
                {s.description && <div className="truncate text-xs text-sand-500">{s.description}</div>}
              </div>
            </button>
          ))}
          <div className="my-1 border-t border-white/[0.06]" />
          <button onClick={() => { setOpen(false); openModal('style'); }} className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-clay-300 hover:bg-white/[0.06]">
            <Plus size={14} /> {t('bar.manageStyles')}
          </button>
        </div>
      )}
    </div>
  );
}

function TokenCounter() {
  const { messages, activeLeafId, contextTokens, draft, settings } = useStudioStore();
  const { t, lang } = useI18n();
  const estimated = useMemo(() => getPath(messages, activeLeafId).slice(-20).reduce((n, m) => n + estimateTokens(m.content), 0), [messages, activeLeafId]);
  const total = Math.max(contextTokens, estimated) + estimateTokens(draft?.content ?? '');
  const limit = 128000;
  const pct = Math.min(100, (total / limit) * 100);
  return (
    <div className="flex items-center gap-2 text-xs text-sand-400" title={t('bar.tokenTitle', { total, max: settings?.max_tokens ?? 0 })}>
      <div className="h-1.5 w-16 overflow-hidden rounded-full bg-white/10">
        <div className={clsx('h-full rounded-full', pct > 80 ? 'bg-amber-400' : 'bg-clay-500')} style={{ width: `${Math.max(2, pct)}%` }} />
      </div>
      <span className="tabular-nums">{total.toLocaleString(lang === 'en' ? 'en-US' : 'tr-TR')} tk</span>
    </div>
  );
}

export function ModeAndAgentBar({ compact = false }: { compact?: boolean }) {
  const {
    mode, setMode, temperature, setTemperature, useTools, setUseTools, strictMode, setStrictMode, sendEmail, setSendEmail,
    mcpServers, settings, rightOpen, setRightOpen,
  } = useStudioStore();
  const { t } = useI18n();
  const toolCount = mcpServers.filter((s) => s.status === 'running').reduce((n, s) => n + s.tools.length, 0);
  return (
    <div className={clsx('flex items-center gap-2 border-b border-white/[0.06]', compact ? 'flex-nowrap px-2 py-1.5' : 'flex-wrap px-4 py-2.5')}>
      {!compact && <div className="flex rounded-xl border border-white/10 bg-ink-900/60 p-0.5">
        <button onClick={() => setMode('chat')} className={clsx('flex items-center gap-1.5 rounded-lg px-3 py-1 text-sm transition-colors',
          mode === 'chat' ? 'bg-clay-500/90 text-white' : 'text-sand-400 hover:text-sand-100')}>
          <MessageSquare size={14} /> {t('mode.chat')}
        </button>
        <button onClick={() => setMode('agent')} className={clsx('flex items-center gap-1.5 rounded-lg px-3 py-1 text-sm transition-colors',
          mode === 'agent' ? 'bg-emerald-600 text-white' : 'text-sand-400 hover:text-sand-100')}>
          <Bot size={14} /> {t('mode.agent')}
        </button>
      </div>}
      <StyleSelector />
      {mode === 'chat' ? (
        <>
          <label className="flex items-center gap-2 rounded-lg border border-white/10 px-2.5 py-1 text-xs text-sand-300" title={t('bar.temperature')}>
            <Thermometer size={13} className="text-clay-400" />
            <input type="range" min={0} max={1.5} step={0.05} value={temperature} onChange={(e) => setTemperature(Number(e.target.value))}
              className="h-1 w-20 accent-clay-500" />
            <span className="w-7 tabular-nums">{temperature.toFixed(2)}</span>
          </label>
          <Toggle checked={useTools} onChange={setUseTools} label={`${t('bar.mcpTools')}${toolCount ? ` (${toolCount})` : ''}`} icon={<Wrench size={12} />}
            title={t('bar.mcpToolsTitle')} />
        </>
      ) : (
        <>
          <Toggle checked={strictMode} onChange={setStrictMode} label="Strict" icon={<ShieldCheck size={12} />}
            title={t('bar.strictTitle')} />
          <Toggle checked={sendEmail} onChange={(v) => {
            setSendEmail(v);
            if (v && settings && (!settings.smtp_password_set || !settings.smtp_to)) {
              useStudioStore.getState().toast('info', t('bar.emailHint'));
            }
          }} label={t('bar.emailOnDone')} icon={<Mail size={12} />} />
        </>
      )}
      <div className={clsx('flex items-center gap-3', !compact && 'ml-auto')}>
        {mode === 'chat' && <TokenCounter />}
        <GitHubIndicator />
        {!compact && (
          <button className="icon-btn" onClick={() => setRightOpen(!rightOpen)} title={t('bar.panel')}>
            <PanelRight size={16} />
          </button>
        )}
      </div>
    </div>
  );
}

export function AgentControlStrip() {
  const { runDetail, pauseRun, resumeRun, cancelRun, setRightTab } = useStudioStore();
  const { t } = useI18n();
  const statusLabel = useStatusLabel();
  const run = runDetail?.run;
  if (!run || !ACTIVE.includes(run.status)) return null;
  const paused = run.status === 'paused';
  return (
    <div className="mx-auto mb-2 w-full max-w-3xl px-4">
      <div className="glass flex items-center gap-3 rounded-xl px-3 py-2 animate-fade-in">
        {paused ? <Pause size={15} className="text-amber-300" /> : <Loader2 size={15} className="animate-spin text-emerald-400" />}
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between text-xs">
            <button onClick={() => setRightTab('output')} className="truncate font-medium text-sand-100 hover:underline">
              {run.name} · {statusLabel(run.status)}
            </button>
            <span className="tabular-nums text-sand-400">{t('run.filesProgress', { done: run.done_files, total: run.total_files || '?', pct: Math.round(run.progress) })}</span>
          </div>
          <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-white/10">
            <div className={clsx('h-full rounded-full transition-all duration-500', paused ? 'bg-amber-400' : 'bg-emerald-500')} style={{ width: `${Math.max(3, run.progress)}%` }} />
          </div>
        </div>
        {paused ? (
          <button className="btn-outline px-2 py-1 text-xs" onClick={resumeRun} title={t('run.resume')}><Play size={13} /> {t('run.resume')}</button>
        ) : (
          <button className="btn-outline px-2 py-1 text-xs" onClick={pauseRun} title={t('run.pause')}><Pause size={13} /> {t('run.pause')}</button>
        )}
        <a className="btn-outline px-2 py-1 text-xs" href={api.downloadUrl(run.id, 'zip')} title={t('run.partialTitle')}>
          <Download size={13} /> {t('run.partial')}
        </a>
        <button className="icon-btn" onClick={cancelRun} title={t('run.cancel')}><Square size={13} /></button>
      </div>
    </div>
  );
}

export function PromptRefinerModal() {
  const { refiner, setRefinerAnswer, submitRefiner, closeRefiner } = useStudioStore();
  const { t } = useI18n();
  if (!refiner.open) return null;
  const busy = refiner.stage !== 'questions';
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm" onMouseDown={(e) => e.target === e.currentTarget && !busy && closeRefiner()}>
      <div className="glass-strong w-full max-w-xl rounded-2xl animate-fade-in">
        <div className="flex items-center gap-2 border-b border-white/[0.06] px-5 py-3.5">
          <Wand2 size={17} className="text-emerald-400" />
          <h2 className="font-medium text-sand-50">{t('refiner.title')}</h2>
          <button className="icon-btn ml-auto" onClick={closeRefiner}><X size={16} /></button>
        </div>
        <div className="max-h-[60vh] space-y-4 overflow-y-auto px-5 py-4">
          {refiner.stage === 'loading' && <Busy text={t('refiner.analyzing')} />}
          {refiner.stage === 'spec' && <Busy text={t('refiner.spec')} />}
          {refiner.stage === 'starting' && <Busy text={t('refiner.starting')} />}
          {refiner.error && <div className="rounded-lg border border-red-400/20 bg-red-400/10 px-3 py-2 text-sm text-red-200">{refiner.error}</div>}
          {refiner.stage === 'questions' && refiner.questions.map((q, i) => (
            <div key={q.id}>
              <div className="mb-1.5 text-sm text-sand-100"><span className="mr-1.5 text-emerald-400">{i + 1}.</span>{q.question}</div>
              {q.hint && <div className="mb-1.5 text-xs text-sand-500">{q.hint}</div>}
              {q.options.length > 0 && (
                <div className="mb-2 flex flex-wrap gap-1.5">
                  {q.options.map((o) => (
                    <button key={o} onClick={() => setRefinerAnswer(q.id, o)}
                      className={clsx('rounded-lg border px-2.5 py-1 text-xs transition-colors',
                        refiner.answers[q.id] === o ? 'border-emerald-400/50 bg-emerald-400/15 text-emerald-100' : 'border-white/10 text-sand-300 hover:bg-white/[0.06]')}>
                      {o}
                    </button>
                  ))}
                </div>
              )}
              <input className="input" placeholder={t('refiner.ownAnswer')} value={refiner.answers[q.id] ?? ''} onChange={(e) => setRefinerAnswer(q.id, e.target.value)} />
            </div>
          ))}
        </div>
        <div className="flex justify-end gap-2 border-t border-white/[0.06] px-5 py-3">
          <button className="btn-ghost" disabled={busy} onClick={() => submitRefiner(true)}>{t('common.skip')}</button>
          <button className="btn bg-emerald-600 text-white hover:bg-emerald-500" disabled={busy} onClick={() => submitRefiner(false)}>
            {t('refiner.answerStart')}
          </button>
        </div>
      </div>
    </div>
  );
}

function Busy({ text }: { text: string }) {
  return <div className="flex items-center gap-2 py-6 text-sm text-sand-300"><Loader2 size={16} className="animate-spin text-emerald-400" /> {text}</div>;
}

export function StyleModal() {
  const { modal, openModal, styles, createStyle, deleteStyle } = useStudioStore();
  const { t } = useI18n();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [prompt, setPrompt] = useState('');
  const [saving, setSaving] = useState(false);
  if (modal !== 'style') return null;
  const custom = styles.filter((s) => !s.is_builtin);
  const save = async () => {
    setSaving(true);
    const ok = await createStyle({ name: name.trim(), description: description.trim(), prompt: prompt.trim() });
    setSaving(false);
    if (ok) { setName(''); setDescription(''); setPrompt(''); openModal(null); }
  };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm" onMouseDown={(e) => e.target === e.currentTarget && openModal(null)}>
      <div className="glass-strong w-full max-w-lg rounded-2xl animate-fade-in">
        <div className="flex items-center gap-2 border-b border-white/[0.06] px-5 py-3.5">
          <Feather size={17} className="text-clay-400" />
          <h2 className="font-medium text-sand-50">{t('styles.title')}</h2>
          <button className="icon-btn ml-auto" onClick={() => openModal(null)}><X size={16} /></button>
        </div>
        <div className="space-y-3 px-5 py-4">
          <div><label className="label">{t('styles.name')}</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder={t('styles.namePh')} /></div>
          <div><label className="label">{t('styles.description')}</label><input className="input" value={description} onChange={(e) => setDescription(e.target.value)} /></div>
          <div><label className="label">{t('styles.prompt')}</label>
            <textarea className="input min-h-[110px]" value={prompt} onChange={(e) => setPrompt(e.target.value)}
              placeholder={t('styles.promptPh')} /></div>
          {custom.length > 0 && (
            <div>
              <div className="label mt-2">{t('styles.custom')}</div>
              <div className="space-y-1">
                {custom.map((s) => (
                  <div key={s.id} className="flex items-center gap-2 rounded-lg bg-white/[0.03] px-3 py-1.5 text-sm">
                    <span className="flex-1 truncate">{s.name}</span>
                    <button className="icon-btn" onClick={() => deleteStyle(s.id)} title={t('common.delete')}><Trash2 size={13} /></button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t border-white/[0.06] px-5 py-3">
          <button className="btn-ghost" onClick={() => openModal(null)}>{t('common.close')}</button>
          <button className="btn-primary" disabled={!name.trim() || !prompt.trim() || saving} onClick={save}>
            {saving && <Loader2 size={14} className="animate-spin" />} {t('styles.create')}
          </button>
        </div>
      </div>
    </div>
  );
}

export default ModeAndAgentBar;
