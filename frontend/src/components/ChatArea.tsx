// FILE: frontend/src/components/ChatArea.tsx
import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import clsx from 'clsx';
import {
  ArrowUp, Brain, Check, ChevronDown, ChevronLeft, ChevronRight, Copy, FileCode2, Loader2, Paperclip, Pencil,
  RefreshCw, Rocket, Sparkles, Square, Wrench, X, AlertTriangle, FolderArchive,
} from 'lucide-react';
import { api, formatBytes, withToken, type Message, type ToolCallInfo } from '@/lib/api';
import { getPath, getSiblings, useStudioStore, type PendingAttachment } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';
import { AgentControlStrip } from '@/components/ModeAndAgentBar';

// ---------------------------------------------------------------------------
// Markdown + kod blokları
// ---------------------------------------------------------------------------

function CodeBlock({ language, code }: { language: string; code: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* pano erişimi yok */
    }
  };
  return (
    <div className="group my-3 overflow-hidden rounded-xl border border-white/[0.08] bg-ink-950/80">
      <div className="flex items-center justify-between border-b border-white/[0.06] bg-white/[0.02] px-3 py-1.5">
        <span className="font-mono text-[11px] uppercase tracking-wider text-sand-500">{language || t('chat.text')}</span>
        <button onClick={copy} className="flex items-center gap-1 text-xs text-sand-400 hover:text-sand-100" title={t('common.copy')}>
          {copied ? <Check size={13} className="text-emerald-400" /> : <Copy size={13} />}
          {copied ? t('chat.copied') : t('common.copy')}
        </button>
      </div>
      <pre className="overflow-x-auto p-3.5 font-mono text-[13px] leading-6 text-sand-100"><code>{code}</code></pre>
    </div>
  );
}

const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="prose-chat">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={{
          pre: ({ children }) => <>{children}</>,
          code: ({ className, children }) => {
            const match = /language-([\w+-]+)/.exec(className ?? '');
            const code = String(children ?? '').replace(/\n$/, '');
            if (!match && !code.includes('\n')) return <code>{children}</code>;
            return <CodeBlock language={match?.[1] ?? ''} code={code} />;
          },
          a: ({ href, children }) => <a href={href ? withToken(href) : href} target="_blank" rel="noreferrer">{children}</a>,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
});

// ---------------------------------------------------------------------------
// Artifact bölütleme
// ---------------------------------------------------------------------------

type Segment = { kind: 'text'; text: string } | { kind: 'artifact'; key: string; title: string; type: string; complete: boolean };

const ATTR = /(\w+)\s*=\s*"([^"]*)"/g;

function splitArtifacts(content: string): Segment[] {
  const out: Segment[] = [];
  let rest = content;
  for (let guard = 0; guard < 50; guard++) {
    const open = rest.search(/<artifact\s/i);
    if (open < 0) break;
    if (open > 0) out.push({ kind: 'text', text: rest.slice(0, open) });
    const tagEnd = rest.indexOf('>', open);
    if (tagEnd < 0) {
      out.push({ kind: 'artifact', key: '', title: 'Artifact', type: 'html', complete: false });
      return out;
    }
    const attrs: Record<string, string> = {};
    for (const m of rest.slice(open, tagEnd).matchAll(ATTR)) attrs[m[1]] = m[2];
    const close = rest.toLowerCase().indexOf('</artifact>', tagEnd);
    const seg: Segment = {
      kind: 'artifact', key: attrs.key ?? attrs.identifier ?? '', title: attrs.title ?? 'Artifact',
      type: attrs.type ?? 'html', complete: close >= 0,
    };
    out.push(seg);
    if (close < 0) return out;
    rest = rest.slice(close + '</artifact>'.length);
  }
  if (rest) out.push({ kind: 'text', text: rest });
  return out;
}

function ArtifactCard({ seg, message }: { seg: Extract<Segment, { kind: 'artifact' }>; message?: Message }) {
  const { t } = useI18n();
  const openArtifact = useStudioStore((s) => s.openArtifact);
  const art = message?.artifacts.find((a) => a.key === seg.key) ?? message?.artifacts[0];
  const clickable = seg.complete && !!art;
  return (
    <button
      disabled={!clickable}
      onClick={() => art && openArtifact(art.key, art.version)}
      className="my-3 flex w-full max-w-md items-center gap-3 rounded-xl border border-white/10 bg-white/[0.03] p-3 text-left transition-colors hover:border-clay-500/40 hover:bg-clay-500/[0.06] disabled:cursor-default"
    >
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-clay-500/15 text-clay-300">
        {seg.complete ? <FileCode2 size={18} /> : <Loader2 size={18} className="animate-spin" />}
      </div>
      <div className="min-w-0">
        <div className="truncate text-sm font-medium text-sand-100">{seg.title}</div>
        <div className="text-xs text-sand-400">
          {seg.complete ? t('chat.artifactCard', { type: seg.type.toUpperCase(), v: art?.version ?? 1 }) : t('chat.generating')}
        </div>
      </div>
    </button>
  );
}

function RichContent({ content, message }: { content: string; message?: Message }) {
  const segments = useMemo(() => splitArtifacts(content), [content]);
  return (
    <>
      {segments.map((seg, i) =>
        seg.kind === 'text' ? (seg.text.trim() ? <Markdown key={i} text={seg.text} /> : null) : <ArtifactCard key={i} seg={seg} message={message} />,
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Düşünme ve araç kutuları
// ---------------------------------------------------------------------------

function ReasoningBadge({ text, live }: { text: string; live: boolean }) {
  const { t } = useI18n();
  const showDefault = useStudioStore((s) => s.streaming) && live;
  const [open, setOpen] = useState(false);
  const isOpen = open || showDefault;
  return (
    <div className="mb-2">
      <button onClick={() => setOpen(!isOpen)} className="chip gap-1.5 border border-violet-400/20 bg-violet-400/10 py-1 text-violet-200 hover:bg-violet-400/15">
        <Brain size={12} className={clsx(live && 'animate-pulse2')} />
        {live ? t('chat.thinking') : t('chat.reasoning')}
        <ChevronDown size={12} className={clsx('transition-transform', isOpen && 'rotate-180')} />
      </button>
      {isOpen && (
        <div className="mt-2 max-h-72 overflow-y-auto whitespace-pre-wrap rounded-lg border-l-2 border-violet-400/30 bg-violet-400/[0.04] px-3 py-2 text-[13px] leading-6 text-sand-300">
          {text}
        </div>
      )}
    </div>
  );
}

function ToolCallBox({ call }: { call: ToolCallInfo }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const pending = call.result == null;
  return (
    <div className="my-2 overflow-hidden rounded-lg border border-white/[0.08] bg-ink-900/60">
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs">
        {pending ? <Loader2 size={13} className="animate-spin text-amber-300" /> : call.is_error
          ? <AlertTriangle size={13} className="text-red-400" /> : <Wrench size={13} className="text-emerald-400" />}
        <span className="font-mono text-sand-200">{call.name}</span>
        {call.server && <span className="chip bg-white/[0.06] text-sand-400">{call.server}</span>}
        <span className="ml-auto text-sand-500">{pending ? t('chat.toolRunning') : call.is_error ? t('chat.toolError') : t('chat.toolDone')}</span>
        <ChevronDown size={13} className={clsx('text-sand-500 transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div className="space-y-2 border-t border-white/[0.06] px-3 py-2 font-mono text-[12px]">
          <div><div className="mb-1 text-sand-500">{t('chat.args')}</div>
            <pre className="whitespace-pre-wrap break-all text-sand-200">{JSON.stringify(call.arguments, null, 2)}</pre></div>
          {!pending && <div><div className="mb-1 text-sand-500">{t('chat.result')}</div>
            <pre className={clsx('max-h-60 overflow-auto whitespace-pre-wrap break-all', call.is_error ? 'text-red-300' : 'text-sand-200')}>{call.result}</pre></div>}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Mesajlar
// ---------------------------------------------------------------------------

function BranchNav({ message }: { message: Message }) {
  const { t } = useI18n();
  const messages = useStudioStore((s) => s.messages);
  const switchBranch = useStudioStore((s) => s.switchBranch);
  const streaming = useStudioStore((s) => s.streaming);
  const siblings = getSiblings(messages, message);
  if (siblings.length < 2) return null;
  const idx = siblings.findIndex((m) => m.id === message.id);
  return (
    <div className="flex items-center gap-0.5 text-xs text-sand-400">
      <button className="icon-btn h-6 w-6" disabled={idx <= 0 || streaming} onClick={() => switchBranch(message.id, -1)} title={t('chat.prevBranch')}>
        <ChevronLeft size={14} />
      </button>
      <span className="tabular-nums">{idx + 1}/{siblings.length}</span>
      <button className="icon-btn h-6 w-6" disabled={idx >= siblings.length - 1 || streaming} onClick={() => switchBranch(message.id, 1)} title="Sonraki dal">
        <ChevronRight size={14} />
      </button>
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const { t } = useI18n();
  const [done, setDone] = useState(false);
  return (
    <button className="icon-btn" title={t('common.copy')} onClick={async () => {
      try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1200); } catch { /* yok */ }
    }}>
      {done ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}
    </button>
  );
}

function UserMessage({ message, pending }: { message: Message; pending?: boolean }) {
  const { t } = useI18n();
  const editMessage = useStudioStore((s) => s.editMessage);
  const streaming = useStudioStore((s) => s.streaming);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(message.content);
  if (editing) {
    return (
      <div className="ml-auto w-full max-w-[85%] animate-fade-in">
        <textarea className="input min-h-[96px] resize-y" value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
        <div className="mt-2 flex justify-end gap-2">
          <button className="btn-ghost" onClick={() => { setEditing(false); setValue(message.content); }}>{t('common.cancel')}</button>
          <button className="btn-primary" disabled={!value.trim() || streaming}
            onClick={() => { setEditing(false); void editMessage(message.id, value.trim()); }}>{t('chat.sendBranch')}</button>
        </div>
      </div>
    );
  }
  return (
    <div className="group ml-auto flex max-w-[85%] flex-col items-end animate-fade-in">
      <div className={clsx('whitespace-pre-wrap rounded-2xl rounded-br-md bg-ink-700/80 px-4 py-2.5 text-[15px] leading-7 text-sand-50', pending && 'opacity-70')}>
        {message.content}
      </div>
      {!pending && (
        <div className="mt-1 flex items-center gap-1 opacity-60 transition-opacity group-hover:opacity-100">
          <BranchNav message={message} />
          <button className="icon-btn" title={t('chat.editBranch')} disabled={streaming} onClick={() => { setValue(message.content); setEditing(true); }}>
            <Pencil size={13} />
          </button>
          <CopyButton text={message.content} />
        </div>
      )}
    </div>
  );
}

function AssistantShell({ children }: { children: ReactNode }) {
  return (
    <div className="flex gap-3 animate-fade-in">
      <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-clay-500/15 text-clay-400">
        <Sparkles size={15} />
      </div>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

function AssistantMessage({ message }: { message: Message }) {
  const { t } = useI18n();
  const regenerate = useStudioStore((s) => s.regenerate);
  const streaming = useStudioStore((s) => s.streaming);
  return (
    <AssistantShell>
      {message.reasoning && <ReasoningBadge text={message.reasoning} live={false} />}
      {message.tool_calls.map((c) => <ToolCallBox key={c.id} call={c} />)}
      <RichContent content={message.content} message={message} />
      <div className="mt-1 flex items-center gap-1 text-xs text-sand-500">
        <BranchNav message={message} />
        <CopyButton text={message.content} />
        <button className="icon-btn" title={t('chat.regenerate')} disabled={streaming} onClick={() => regenerate(message.id)}>
          <RefreshCw size={13} />
        </button>
        {message.completion_tokens > 0 && <span className="ml-1 tabular-nums">{message.completion_tokens} token</span>}
      </div>
    </AssistantShell>
  );
}

function DraftMessage() {
  const draft = useStudioStore((s) => s.draft);
  if (!draft) return null;
  const empty = !draft.content && !draft.reasoning && !draft.toolCalls.length;
  return (
    <AssistantShell>
      {draft.reasoning && <ReasoningBadge text={draft.reasoning} live={!draft.content} />}
      {draft.toolCalls.map((c) => <ToolCallBox key={c.id} call={c} />)}
      {empty ? (
        <div className="flex items-center gap-1.5 py-2">
          {[0, 1, 2].map((i) => <span key={i} className="h-1.5 w-1.5 rounded-full bg-clay-400 animate-pulse2" style={{ animationDelay: `${i * 0.18}s` }} />)}
        </div>
      ) : (
        <RichContent content={draft.content} />
      )}
    </AssistantShell>
  );
}

// ---------------------------------------------------------------------------
// Yazma alanı
// ---------------------------------------------------------------------------

interface InFlight { id: number; name: string; size: number; loaded: number; phase: 'uploading' | 'processing' }
let inflightSeq = 1;

function AttachmentChip({ file, onDetach, onDelete }: { file: PendingAttachment; onDetach: () => void; onDelete: () => void }) {
  const { t } = useI18n();
  const [confirming, setConfirming] = useState(false);
  const archive = file.type === 'archive';
  return (
    <span className="chip max-w-full gap-1.5 bg-white/[0.06] py-1 text-sand-200" title={file.manifest.slice(0, 600)}>
      {archive ? <FolderArchive size={12} className="shrink-0 text-clay-400" /> : <Paperclip size={11} className="shrink-0" />}
      <span className="truncate">{file.name}</span>
      <span className="shrink-0 text-sand-500">{archive ? `${t('sidebar.fileCount', { n: file.file_count })} · ` : ''}{formatBytes(file.disk_size)}</span>
      {confirming ? (
        <span className="flex shrink-0 items-center gap-1 pl-1">
          <button onClick={onDelete} className="rounded bg-red-500/20 px-1.5 text-red-200 hover:bg-red-500/30" title={t('chat.deleteDiskTitle')}>{t('chat.deleteDisk')}</button>
          <button onClick={onDetach} className="rounded bg-white/10 px-1.5 hover:bg-white/20" title={t('chat.detachTitle')}>{t('chat.detach')}</button>
          <button onClick={() => setConfirming(false)} className="text-sand-500 hover:text-sand-100"><X size={11} /></button>
        </span>
      ) : (
        <button onClick={() => setConfirming(true)} className="ml-0.5 shrink-0 text-sand-500 hover:text-sand-100" title={t('chat.detach')}><X size={11} /></button>
      )}
    </span>
  );
}

function Composer() {
  const { t } = useI18n();
  const { mode, setMode, streaming, sendMessage, stopStreaming, startAgent, startEditRun, toast, refiner, settings, deleteUpload, refreshUploads } = useStudioStore();
  const [text, setText] = useState('');
  const [files, setFiles] = useState<PendingAttachment[]>([]);
  const [inflight, setInflight] = useState<InFlight[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const maxMb = settings?.max_upload_mb ?? 100;

  useEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 260)}px`;
  }, [text]);

  const uploadOne = async (file: File) => {
    if (file.size > maxMb * 1024 * 1024) {
      toast('error', t('chat.tooBig', { name: file.name, size: formatBytes(file.size), max: maxMb }));
      return;
    }
    const id = inflightSeq++;
    setInflight((list) => [...list, { id, name: file.name, size: file.size, loaded: 0, phase: 'uploading' }]);
    try {
      const res = await api.uploadFile(file, (p) => {
        setInflight((list) => list.map((x) => (x.id === id ? { ...x, loaded: p.loaded, phase: p.phase } : x)));
      });
      setFiles((prev) => [...prev, {
        upload_id: res.upload_id, name: res.name, type: res.type, file_count: res.file_count,
        disk_size: res.disk_size, manifest: res.manifest ?? '',
      }]);
      if (res.type === 'archive') {
        toast('success', t('chat.archiveIndexed', { name: res.name, n: res.file_count }));
      }
      if (res.warnings.length) toast('info', `${res.name}: ${res.warnings.slice(0, 2).join(' · ')}`);
      void refreshUploads();
    } catch (err) {
      toast('error', `${file.name}: ${(err as Error).message}`);
    } finally {
      setInflight((list) => list.filter((x) => x.id !== id));
    }
  };

  const onFiles = async (list: FileList | null) => {
    if (!list?.length) return;
    const picked = Array.from(list);
    if (fileRef.current) fileRef.current.value = '';
    await Promise.all(picked.map((f) => uploadOne(f)));
  };

  const submit = () => {
    const value = text.trim();
    if (streaming || inflight.length || (!value && !files.length)) return;
    if (mode === 'agent') {
      if (!value) {
        if (files.length) toast('info', t('chat.writeChange'));
        return;
      }
      if (files.length) {
        // Güncelleme modu: eklenen proje temel alınır, istek onun üzerine uygulanır.
        const target = files.find((f) => f.type === 'archive') ?? files[0];
        const others = files.filter((f) => f.upload_id !== target.upload_id);
        const request = others.length ? `${value}\n\nEk bağlam:\n${others.map((f) => f.manifest).join('\n\n')}` : value;
        void startEditRun(request, target.upload_id);
      } else {
        void startAgent(value);
      }
    } else {
      void sendMessage(value, files);
    }
    setText('');
    setFiles([]);
  };

  const agent = mode === 'agent';
  const busy = inflight.length > 0;
  const editTarget = files.find((f) => f.type === 'archive') ?? files[0];
  const editMode = agent && !!editTarget;
  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-4">
      <div
        onDragOver={(e) => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); setDragOver(true); } }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => { e.preventDefault(); setDragOver(false); void onFiles(e.dataTransfer.files); }}
        className={clsx('glass rounded-2xl p-2 transition-colors focus-within:border-clay-500/40', agent && 'border-emerald-400/20',
          dragOver && 'border-clay-500/60 bg-clay-500/[0.06]')}>
        {editMode && editTarget && (
          <div className="mx-2 mb-1 mt-1 flex items-start gap-2 rounded-lg border border-emerald-400/25 bg-emerald-400/[0.07] px-2.5 py-1.5 text-xs leading-5 text-emerald-100">
            <Wrench size={13} className="mt-0.5 shrink-0" />
            <span><b>{t('chat.editModeTitle')}:</b> <span className="font-mono">{editTarget.name}</span> — {t('chat.editModeBody')}</span>
          </div>
        )}
        {!agent && files.some((f) => f.type === 'archive') && (
          <div className="mx-2 mb-1 mt-1 flex items-center gap-2 text-xs text-sand-400">
            <Wrench size={12} className="shrink-0 text-clay-400" />
            {t('chat.switchHint')}
            <button className="font-medium text-clay-300 underline underline-offset-2 hover:text-clay-200" onClick={() => setMode('agent')}>{t('chat.switchToAgent')}</button>
          </div>
        )}
        {(files.length > 0 || inflight.length > 0) && (
          <div className="flex flex-wrap gap-1.5 px-2 pt-1">
            {files.map((f) => (
              <AttachmentChip key={f.upload_id} file={f}
                onDetach={() => setFiles((list) => list.filter((x) => x.upload_id !== f.upload_id))}
                onDelete={() => {
                  setFiles((list) => list.filter((x) => x.upload_id !== f.upload_id));
                  void deleteUpload(f.upload_id);
                }} />
            ))}
            {inflight.map((u) => {
              const pct = u.size ? Math.round((u.loaded / u.size) * 100) : 0;
              return (
                <span key={u.id} className="chip min-w-[180px] flex-col items-stretch gap-1 bg-white/[0.06] py-1 text-sand-200">
                  <span className="flex items-center gap-1.5">
                    <Loader2 size={11} className="shrink-0 animate-spin text-clay-400" />
                    <span className="truncate">{u.name}</span>
                    <span className="ml-auto shrink-0 text-sand-500">
                      {u.phase === 'processing' ? t('chat.parsing') : `%${pct} · ${formatBytes(u.size)}`}
                    </span>
                  </span>
                  <span className="h-1 overflow-hidden rounded-full bg-white/10">
                    <span className={clsx('block h-full rounded-full bg-clay-500 transition-all', u.phase === 'processing' && 'animate-pulse2')}
                      style={{ width: `${u.phase === 'processing' ? 100 : Math.max(3, pct)}%` }} />
                  </span>
                </span>
              );
            })}
          </div>
        )}
        <textarea
          ref={areaRef}
          rows={1}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          placeholder={editMode ? t('chat.phEdit') : agent ? t('chat.phAgent') : t('chat.phChat')}
          className="max-h-[260px] w-full resize-none bg-transparent px-2.5 py-2 text-[15px] leading-6 text-sand-50 outline-none placeholder:text-sand-500"
        />
        <div className="flex items-center justify-between px-1">
          <div className="flex items-center gap-1">
            <input ref={fileRef} type="file" multiple hidden data-testid="composer-file" onChange={(e) => onFiles(e.target.files)} />
            <button className="icon-btn h-8 w-8" title={`Dosya veya proje ZIP'i ekle (PDF, DOCX, XLSX, CSV, IPYNB, kod… en fazla ${maxMb} MB)`}
              onClick={() => fileRef.current?.click()}>
              <Paperclip size={16} />
            </button>
          </div>
          {streaming ? (
            <button className="flex h-8 w-8 items-center justify-center rounded-lg bg-sand-100 text-ink-900 hover:bg-white" onClick={stopStreaming} title="Durdur">
              <Square size={13} fill="currentColor" />
            </button>
          ) : (
            <button
              className={clsx('flex h-8 items-center justify-center gap-1.5 rounded-lg px-2.5 text-white disabled:opacity-30',
                agent ? 'bg-emerald-600 hover:bg-emerald-500' : 'bg-clay-500 hover:bg-clay-600')}
              disabled={(!text.trim() && !files.length) || refiner.open || busy}
              onClick={submit}
              title={busy ? t('chat.waitUpload') : editMode ? t('chat.updateProject') : agent ? t('chat.startAgent') : t('chat.send')}
            >
              {editMode ? <><Wrench size={15} /><span className="text-sm font-medium">{t('chat.update')}</span></>
                : agent ? <><Rocket size={15} /><span className="text-sm font-medium">{t('chat.start')}</span></> : <ArrowUp size={17} />}
            </button>
          )}
        </div>
      </div>
      <p className="mt-2 text-center text-[11px] text-sand-500">
        {t('chat.disclaimer')}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Ana alan
// ---------------------------------------------------------------------------

export function ChatArea() {
  const { t } = useI18n();
  const { messages, activeLeafId, pendingUser, draft, mode, settings, openModal } = useStudioStore();
  const path = useMemo(() => getPath(messages, activeLeafId), [messages, activeLeafId]);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [path.length, draft?.content, draft?.reasoning, draft?.toolCalls.length, pendingUser]);

  const empty = path.length === 0 && !pendingUser && !draft;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div
        ref={scrollRef}
        className="min-h-0 flex-1 overflow-y-auto"
        onScroll={(e) => {
          const el = e.currentTarget;
          stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
        }}
      >
        {empty ? (
          <div className="flex h-full flex-col items-center justify-center px-6 text-center">
            <div className="mb-5 flex h-14 w-14 items-center justify-center rounded-2xl bg-clay-500/15 text-clay-400 shadow-glass">
              {mode === 'agent' ? <Rocket size={26} /> : <Sparkles size={26} />}
            </div>
            <h1 className="font-serif text-3xl text-sand-50">{mode === 'agent' ? t('chat.heroAgent') : t('chat.heroChat')}</h1>
            <p className="mt-3 max-w-md text-sm text-sand-400">
              {mode === 'agent'
                ? t('chat.heroAgentBody')
                : t('chat.heroChatBody')}
            </p>
            {settings && !settings.api_key_set && (
              <button className="btn-outline mt-5" onClick={() => openModal('settings')}>{t('chat.setKey')}</button>
            )}
          </div>
        ) : (
          <div className="mx-auto flex max-w-3xl flex-col gap-6 px-4 py-8">
            {path.map((m) => (m.role === 'user' ? <UserMessage key={m.id} message={m} /> : <AssistantMessage key={m.id} message={m} />))}
            {pendingUser && <UserMessage message={pendingUser} pending />}
            <DraftMessage />
          </div>
        )}
      </div>
      <AgentControlStrip />
      <Composer />
    </div>
  );
}

export default ChatArea;
