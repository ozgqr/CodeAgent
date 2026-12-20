// FILE: frontend/src/components/RightPanel.tsx
import { useEffect, useMemo, useRef, useState } from 'react';
import clsx from 'clsx';
import { SandpackLayout, SandpackPreview, SandpackProvider } from '@codesandbox/sandpack-react';
import {
  AlertTriangle, Braces, Check, ChevronDown, ChevronRight, Code2, Copy, Download, Eye, File, FileArchive, FileText,
  Folder, FolderOpen, Loader2, Pause, Play, Square, Terminal, X, Bug, Wrench, Info, ScrollText, ListTree, Eraser, RotateCcw, Github,
} from 'lucide-react';
import { api, formatBytes, type AgentEvent, type AgentRun, type Artifact, type CleanupStatus, type RunFileStatus, type TreeNode } from '@/lib/api';
import { collectArtifacts, useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';

// ---------------------------------------------------------------------------
// Artifacts
// ---------------------------------------------------------------------------

const REACT_BUILTINS = new Set(['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime']);

function reactFiles(code: string): { files: Record<string, string>; deps: Record<string, string> } {
  const deps: Record<string, string> = {};
  for (const m of code.matchAll(/from\s+['"]([^'"./][^'"]*)['"]/g)) {
    const spec = m[1];
    const pkg = spec.startsWith('@') ? spec.split('/').slice(0, 2).join('/') : spec.split('/')[0];
    if (!REACT_BUILTINS.has(spec) && !REACT_BUILTINS.has(pkg)) deps[pkg] = 'latest';
  }
  let app = code;
  if (!/export\s+default/.test(app)) {
    const fn = /(?:function|const)\s+([A-Z]\w*)/.exec(app);
    if (fn) app += `\n\nexport default ${fn[1]};\n`;
  }
  return { files: { '/App.tsx': app }, deps };
}

function ArtifactPreview({ artifact }: { artifact: Artifact }) {
  if (artifact.type === 'svg') {
    const doc = `<!doctype html><html><body style="margin:0;display:grid;place-items:center;min-height:100vh;background:#fff">${artifact.content}</body></html>`;
    return <iframe title={artifact.title} srcDoc={doc} sandbox="" className="h-full w-full rounded-lg bg-white" />;
  }
  if (artifact.type === 'react') {
    const { files, deps } = reactFiles(artifact.content);
    return (
      <SandpackProvider key={`${artifact.key}-${artifact.version}`} template="react-ts" theme="dark" files={files}
        customSetup={{ dependencies: deps }} options={{ externalResources: ['https://cdn.tailwindcss.com'] }}>
        <SandpackLayout style={{ height: '100%', border: 0, borderRadius: 8 }}>
          <SandpackPreview style={{ height: '100%' }} showOpenInCodeSandbox={false} showRefreshButton />
        </SandpackLayout>
      </SandpackProvider>
    );
  }
  return (
    <SandpackProvider key={`${artifact.key}-${artifact.version}`} template="static" theme="dark" files={{ '/index.html': artifact.content }}>
      <SandpackLayout style={{ height: '100%', border: 0, borderRadius: 8 }}>
        <SandpackPreview style={{ height: '100%' }} showOpenInCodeSandbox={false} showRefreshButton />
      </SandpackLayout>
    </SandpackProvider>
  );
}

function ArtifactsTab() {
  const { messages, selectedArtifact, openArtifact, draft } = useStudioStore();
  const { t } = useI18n();
  const groups = useMemo(() => collectArtifacts(messages), [messages]);
  const [view, setView] = useState<'preview' | 'code'>('preview');
  const [copied, setCopied] = useState(false);
  const keys = [...groups.keys()];
  const key = selectedArtifact && groups.has(selectedArtifact.key) ? selectedArtifact.key : keys[keys.length - 1];
  const versions = key ? groups.get(key) ?? [] : [];
  const artifact = versions.find((a) => a.version === selectedArtifact?.version) ?? versions[versions.length - 1];
  const generating = !!draft && /<artifact\s/i.test(draft.content) && !/<\/artifact>/i.test(draft.content.slice(draft.content.search(/<artifact\s/i)));

  if (!artifact) {
    return (
      <div className="flex h-full flex-col items-center justify-center px-8 text-center text-sm text-sand-400">
        {generating ? <Loader2 className="mb-3 animate-spin text-clay-400" /> : <Braces className="mb-3 text-sand-500" />}
        {generating ? t('panel.artifactGenerating') : t('panel.noArtifact')}
      </div>
    );
  }
  const ext = artifact.type === 'react' ? 'tsx' : artifact.type;
  const download = () => {
    const blob = new Blob([artifact.content], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${artifact.key}-v${artifact.version}.${ext}`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-white/[0.06] px-3 py-2">
        <select className="input w-auto max-w-[180px] py-1 text-xs" value={key} onChange={(e) => {
          const list = groups.get(e.target.value) ?? [];
          const last = list[list.length - 1];
          if (last) openArtifact(last.key, last.version);
        }}>
          {keys.map((k) => <option key={k} value={k}>{(groups.get(k) ?? [])[0]?.title ?? k}</option>)}
        </select>
        <div className="flex items-center gap-1" title={t('panel.versions')}>
          {versions.map((v) => (
            <button key={v.version} onClick={() => openArtifact(v.key, v.version)}
              className={clsx('chip border py-1', v.version === artifact.version ? 'border-clay-500/50 bg-clay-500/15 text-clay-200' : 'border-white/10 text-sand-400 hover:text-sand-100')}>
              v{v.version}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-1">
          <div className="flex rounded-lg border border-white/10 p-0.5">
            <button onClick={() => setView('preview')} className={clsx('rounded-md px-2 py-0.5 text-xs', view === 'preview' ? 'bg-white/10 text-sand-50' : 'text-sand-400')}>
              <Eye size={13} className="mr-1 inline" />{t('panel.preview')}
            </button>
            <button onClick={() => setView('code')} className={clsx('rounded-md px-2 py-0.5 text-xs', view === 'code' ? 'bg-white/10 text-sand-50' : 'text-sand-400')}>
              <Code2 size={13} className="mr-1 inline" />{t('panel.code')}
            </button>
          </div>
          <button className="icon-btn" title={t('common.copy')} onClick={async () => {
            try { await navigator.clipboard.writeText(artifact.content); setCopied(true); setTimeout(() => setCopied(false), 1200); } catch { /* yok */ }
          }}>{copied ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}</button>
          <button className="icon-btn" title={t('common.download')} onClick={download}><Download size={14} /></button>
        </div>
      </div>
      <div className="min-h-0 flex-1 p-2">
        {view === 'preview' ? <ArtifactPreview artifact={artifact} /> : (
          <pre className="h-full overflow-auto rounded-lg bg-ink-950/80 p-3 font-mono text-[12.5px] leading-6 text-sand-100">{artifact.content}</pre>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Proje çıktısı ve günlük
// ---------------------------------------------------------------------------

const KIND_STYLE: Record<string, { label: string; cls: string; icon: React.ReactNode }> = {
  plan: { label: 'PLAN', cls: 'bg-sky-400/15 text-sky-200', icon: <ListTree size={11} /> },
  file: { label: 'DOSYA', cls: 'bg-white/10 text-sand-200', icon: <File size={11} /> },
  ast: { label: 'AST', cls: 'bg-indigo-400/15 text-indigo-200', icon: <Braces size={11} /> },
  imports: { label: 'IMPORT', cls: 'bg-cyan-400/15 text-cyan-200', icon: <Braces size={11} /> },
  todo: { label: 'TODO', cls: 'bg-yellow-400/15 text-yellow-200', icon: <ScrollText size={11} /> },
  sandbox: { label: 'SANDBOX', cls: 'bg-emerald-400/15 text-emerald-200', icon: <Terminal size={11} /> },
  stdout: { label: 'STDOUT', cls: 'bg-white/5 text-sand-400', icon: <Terminal size={11} /> },
  stderr: { label: 'STDERR', cls: 'bg-red-400/10 text-red-300', icon: <Terminal size={11} /> },
  patch: { label: 'PATCH', cls: 'bg-fuchsia-400/15 text-fuchsia-200', icon: <Wrench size={11} /> },
  rewrite: { label: 'REWRITE', cls: 'bg-fuchsia-400/15 text-fuchsia-200', icon: <Wrench size={11} /> },
  info: { label: 'BİLGİ', cls: 'bg-white/5 text-sand-300', icon: <Info size={11} /> },
  warning: { label: 'UYARI', cls: 'bg-amber-400/15 text-amber-200', icon: <AlertTriangle size={11} /> },
  error: { label: 'HATA', cls: 'bg-red-400/15 text-red-200', icon: <Bug size={11} /> },
  done: { label: 'BİTTİ', cls: 'bg-emerald-400/15 text-emerald-200', icon: <Check size={11} /> },
};

function eventOk(ev: AgentEvent): boolean | null {
  const ok = ev.data?.ok;
  if (typeof ok === 'boolean') return ok;
  if (ev.kind === 'sandbox' && typeof ev.data?.classification === 'string') return ev.data.classification !== 'code_error';
  return null;
}

const CHANGE_BADGE: Partial<Record<RunFileStatus, { letter: string; cls: string; title: string }>> = {
  modified: { letter: 'D', cls: 'bg-amber-400/20 text-amber-200', title: 'Değişti' },
  created: { letter: 'Y', cls: 'bg-emerald-400/20 text-emerald-200', title: 'Yeni' },
  deleted: { letter: 'S', cls: 'bg-red-400/20 text-red-200', title: 'Silindi' },
};

function TreeView({ node, depth, selected, onSelect, statuses, expandAll = false }: {
  node: TreeNode; depth: number; selected: string | null; onSelect: (p: string) => void; statuses: Map<string, RunFileStatus>;
  expandAll?: boolean;
}) {
  const [open, setOpen] = useState(depth < 2 || expandAll);
  useEffect(() => { if (expandAll) setOpen(true); }, [expandAll]);
  if (node.type === 'file') {
    const status = statuses.get(node.path);
    const isPending = status === 'pending';
    const badge = status ? CHANGE_BADGE[status] : undefined;
    return (
      <button onClick={() => !isPending && onSelect(node.path)} style={{ paddingLeft: depth * 12 + 8 }}
        className={clsx('flex w-full items-center gap-1.5 rounded-md py-0.5 pr-2 text-left text-[12.5px]',
          selected === node.path ? 'bg-clay-500/15 text-clay-100' : 'text-sand-300 hover:bg-white/[0.05]', isPending && 'opacity-40')}>
        {isPending ? <Loader2 size={12} className="shrink-0 animate-spin" /> : <FileText size={12} className="shrink-0 text-sand-500" />}
        <span className={clsx('truncate', status === 'deleted' && 'line-through opacity-60')}>{node.name}</span>
        {badge && <span title={badge.title} className={clsx('shrink-0 rounded px-1 text-[9px] font-bold', badge.cls)}>{badge.letter}</span>}
        {!isPending && status !== 'deleted' && node.size != null && <span className="ml-auto shrink-0 text-[10px] text-sand-500">{formatBytes(node.size)}</span>}
      </button>
    );
  }
  return (
    <div>
      {depth > 0 && (
        <button onClick={() => setOpen(!open)} style={{ paddingLeft: depth * 12 - 4 }} className="flex w-full items-center gap-1 rounded-md py-0.5 text-left text-[12.5px] text-sand-200 hover:bg-white/[0.05]">
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          {open ? <FolderOpen size={12} className="text-clay-400" /> : <Folder size={12} className="text-clay-400" />}
          {node.name}
        </button>
      )}
      {(open || depth === 0) && node.children?.map((c) => (
        <TreeView key={c.path} node={c} depth={depth + 1} selected={selected} onSelect={onSelect} statuses={statuses} expandAll={expandAll} />
      ))}
    </div>
  );
}

/** Gereksiz / tekrarlayan dosya temizliği: önizleme → onay → çift çıktı (orijinal + temizlenmiş) → tek tıkla geri yükleme. */
function CleanupPanel({ run }: { run: AgentRun }) {
  const { refreshRunDetail, toast } = useStudioStore();
  const { t } = useI18n();
  const [status, setStatus] = useState<CleanupStatus | null>(null);
  const [preview, setPreview] = useState<CleanupStatus | null>(null);
  const [busy, setBusy] = useState<'' | 'preview' | 'clean' | 'restore'>('');
  const [open, setOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setPreview(null);
    setOpen(false);
    api.cleanupStatus(run.id).then((st) => { if (!cancelled) setStatus(st); }).catch(() => { if (!cancelled) setStatus(null); });
    return () => { cancelled = true; };
  }, [run.id, run.status]);

  const doPreview = async () => {
    setBusy('preview');
    try {
      setPreview(await api.cleanupStatus(run.id, true));
      setOpen(true);
    } catch (err) {
      toast('error', (err as Error).message);
    } finally {
      setBusy('');
    }
  };
  const doClean = async () => {
    setBusy('clean');
    try {
      const st = await api.cleanupRun(run.id);
      setStatus(st);
      setPreview(null);
      setOpen(true);
      toast('success', t('cleanup.done', { n: st.removed_count }));
      await refreshRunDetail();
    } catch (err) {
      toast('error', (err as Error).message);
    } finally {
      setBusy('');
    }
  };
  const doRestore = async () => {
    if (!confirm(t('cleanup.confirmRestore'))) return;
    setBusy('restore');
    try {
      setStatus(await api.cleanupRestore(run.id));
      toast('success', t('cleanup.restored'));
      await refreshRunDetail();
    } catch (err) {
      toast('error', (err as Error).message);
    } finally {
      setBusy('');
    }
  };

  const cleaned = status?.has_cleanup;
  const list = preview?.removed ?? status?.removed ?? [];
  const suspects = preview?.suspects ?? status?.suspects ?? [];
  return (
    <div className="rounded-lg border border-white/[0.08] bg-white/[0.02] px-2 py-1.5 text-xs" data-testid="cleanup-panel">
      <div className="flex flex-wrap items-center gap-1.5">
        <Eraser size={12} className="text-clay-300" />
        <span className="text-sand-300">
          {cleaned
            ? (status?.restored ? t('cleanup.stateRestored') : t('cleanup.stateCleaned', { n: status?.removed_count ?? 0, size: formatBytes(status?.space_saved ?? 0) }))
            : t('cleanup.title')}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-1">
          {!preview && (
            <button className="btn-outline px-2 py-0.5 text-xs" disabled={busy !== ''} onClick={() => void doPreview()} title={t('cleanup.title')}>
              {busy === 'preview' ? <Loader2 size={12} className="animate-spin" /> : <Eraser size={12} />} {cleaned ? t('cleanup.again') : t('cleanup.action')}
            </button>
          )}
          {cleaned && (
            <>
              <a className="btn-outline px-2 py-0.5 text-xs" href={api.downloadUrl(run.id, 'original')} title={status?.original_zip ?? ''}>
                <FileArchive size={12} /> {t('cleanup.original')}
              </a>
              <a className={clsx('btn-outline px-2 py-0.5 text-xs', status?.restored && 'opacity-60')} href={api.downloadUrl(run.id, 'cleaned')} title={status?.cleaned_zip ?? ''}>
                <FileArchive size={12} /> {t('cleanup.cleaned')}
              </a>
              {!status?.restored && (
                <button className="btn-outline px-2 py-0.5 text-xs" disabled={busy !== ''} onClick={() => void doRestore()}>
                  {busy === 'restore' ? <Loader2 size={12} className="animate-spin" /> : <RotateCcw size={12} />} {t('cleanup.restore')}
                </button>
              )}
            </>
          )}
          {(list.length > 0 || suspects.length > 0) && (
            <button className="icon-btn h-6 w-6" onClick={() => setOpen(!open)} title={t('cleanup.details')}>
              {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
            </button>
          )}
        </div>
      </div>
      {preview && (
        <div className="mt-1.5 flex flex-wrap items-center gap-2 rounded-md bg-amber-400/[0.07] px-2 py-1.5 text-amber-100">
          {preview.removed.length
            ? t('cleanup.previewCount', { n: preview.removed.length })
            : t('cleanup.nothing')}
          <div className="ml-auto flex gap-1">
            <button className="btn-ghost px-2 py-0.5 text-xs" onClick={() => { setPreview(null); setOpen(false); }}>{t('common.cancel')}</button>
            {preview.removed.length > 0 && (
              <button className="btn-primary px-2 py-0.5 text-xs" disabled={busy !== ''} onClick={() => void doClean()}>
                {busy === 'clean' && <Loader2 size={12} className="animate-spin" />} {t('cleanup.confirm')}
              </button>
            )}
          </div>
        </div>
      )}
      {open && (list.length > 0 || suspects.length > 0) && (
        <div className="mt-1.5 max-h-40 overflow-y-auto rounded-md bg-ink-950/50 p-1.5 font-mono text-[11px]">
          {list.map((item) => (
            <div key={item.path} className="flex gap-2 text-sand-300">
              <span className="text-red-300">−</span><span className="min-w-0 flex-1 truncate" title={item.path}>{item.path}</span>
              <span className="shrink-0 text-sand-500">{item.reason}</span>
            </div>
          ))}
          {suspects.length > 0 && <div className="mt-1 text-sand-500">{t('cleanup.suspects')}</div>}
          {suspects.map((item) => (
            <div key={`s-${item.path}`} className="flex gap-2 text-sand-500">
              <span>?</span><span className="min-w-0 flex-1 truncate">{item.path}</span><span className="shrink-0">{item.reason}</span>
            </div>
          ))}
          {cleaned && <a className="mt-1 inline-block text-clay-300 underline" href={api.downloadUrl(run.id, 'cleanup')}>{t('cleanup.report')}</a>}
        </div>
      )}
    </div>
  );
}

function OutputTab() {
  const { runs, activeRunId, runDetail, runEvents, selectRun, pauseRun, resumeRun, cancelRun, toast } = useStudioStore();
  const { t, lang } = useI18n();
  const [selected, setSelected] = useState<string | null>(null);
  const [content, setContent] = useState<string>('');
  const [loadingFile, setLoadingFile] = useState(false);
  const [showStdout, setShowStdout] = useState(true);
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [view, setView] = useState<'content' | 'diff'>('content');
  const [diffText, setDiffText] = useState('');
  const logRef = useRef<HTMLDivElement>(null);
  const run = runDetail?.run;
  const statuses = useMemo(() => new Map((runDetail?.files ?? []).map((f) => [f.path, f.status] as const)), [runDetail]);
  const editRun = runDetail?.run.mode === 'edit';
  const changedPaths = useMemo(() => (runDetail?.files ?? []).filter((f) => ['modified', 'created', 'deleted'].includes(f.status)).map((f) => f.path), [runDetail]);
  const visibleTree = useMemo<TreeNode | null>(() => {
    const tree = runDetail?.tree ?? null;
    if (!tree || !onlyChanged) return tree;
    const keep = new Set(changedPaths);
    const prune = (n: TreeNode): TreeNode | null => {
      if (n.type === 'file') return keep.has(n.path) ? n : null;
      const children = (n.children ?? []).map(prune).filter((c): c is TreeNode => c !== null);
      return children.length || n.path === '' ? { ...n, children } : null;
    };
    return prune(tree);
  }, [runDetail, onlyChanged, changedPaths]);
  const selectedStatus = selected ? statuses.get(selected) : undefined;
  const canDiff = editRun && !!selectedStatus && ['modified', 'created', 'deleted'].includes(selectedStatus);
  const visibleEvents = showStdout ? runEvents : runEvents.filter((e) => e.kind !== 'stdout' && e.kind !== 'stderr');

  useEffect(() => { setSelected(null); setContent(''); setDiffText(''); }, [activeRunId]);
  useEffect(() => {
    if (!selected || activeRunId == null || !canDiff || view !== 'diff') return;
    let cancelled = false;
    api.getRunDiff(activeRunId, selected)
      .then((r) => { if (!cancelled) setDiffText(r.diff || '(fark yok)'); })
      .catch((err: Error) => { if (!cancelled) setDiffText(`Fark alınamadı: ${err.message}`); });
    return () => { cancelled = true; };
  }, [selected, activeRunId, canDiff, view, runDetail?.files.length]);
  useEffect(() => { if (selectedStatus === 'deleted') setView('diff'); }, [selectedStatus]);
  useEffect(() => {
    const el = logRef.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
  }, [runEvents.length]);
  useEffect(() => {
    if (!selected || activeRunId == null || statuses.get(selected) === 'deleted') return;
    let cancelled = false;
    setLoadingFile(true);
    api.getRunFile(activeRunId, selected)
      .then((r) => { if (!cancelled) setContent(r.content); })
      .catch((err: Error) => { if (!cancelled) { setContent(''); toast('error', err.message); } })
      .finally(() => { if (!cancelled) setLoadingFile(false); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, activeRunId, runDetail?.files.length, toast]);

  if (!runs.length || activeRunId == null) {
    return (
      <div className="flex h-full flex-col items-center justify-center px-8 text-center text-sm text-sand-400">
        <FileArchive className="mb-3 text-sand-500" />
        {t('panel.noRuns')}
      </div>
    );
  }
  const active = run && ['queued', 'planning', 'generating', 'validating', 'packaging', 'paused'].includes(run.status);
  const hasFiles = (runDetail?.files ?? []).some((f) => f.status !== 'pending' && f.status !== 'deleted');
  const statusCls = run?.status === 'completed' ? 'bg-emerald-400/15 text-emerald-200' : run?.status === 'failed' ? 'bg-red-400/15 text-red-200'
    : run?.status === 'cancelled' ? 'bg-white/10 text-sand-300' : 'bg-sky-400/15 text-sky-200';

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="space-y-2 border-b border-white/[0.06] px-3 py-2.5">
        <div className="flex items-center gap-2">
          <select className="input w-auto flex-1 py-1 text-xs" value={activeRunId} onChange={(e) => void selectRun(Number(e.target.value))}>
            {runs.map((r) => <option key={r.id} value={r.id}>#{r.id} · {r.name} · {t(`status.${r.status}`)}</option>)}
          </select>
          {run && <span className={clsx('chip py-1', statusCls)}>{t(`status.${run.status}`)}</span>}
        </div>
        {run && (
          <>
            <div className="h-1.5 overflow-hidden rounded-full bg-white/10">
              <div className={clsx('h-full rounded-full transition-all duration-500', run.status === 'failed' ? 'bg-red-400' : run.status === 'paused' ? 'bg-amber-400' : 'bg-emerald-500')}
                style={{ width: `${Math.max(2, run.progress)}%` }} />
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs text-sand-400">{t('run.filesProgress', { done: run.done_files, total: run.total_files, pct: Math.round(run.progress) })}
                {run.email_status && run.email_status !== 'skipped' && ` · ${t('run.email')}: ${run.email_status}`}</span>
              <div className="ml-auto flex items-center gap-1">
                {active && (run.status === 'paused'
                  ? <button className="btn-outline px-2 py-0.5 text-xs" onClick={resumeRun}><Play size={12} /> {t('run.resume')}</button>
                  : <button className="btn-outline px-2 py-0.5 text-xs" onClick={pauseRun}><Pause size={12} /> {t('run.pause')}</button>)}
                {active && <button className="icon-btn" title={t('run.cancel')} onClick={cancelRun}><Square size={12} /></button>}
                <a className={clsx('btn-outline px-2 py-0.5 text-xs', !hasFiles && 'pointer-events-none opacity-40')} href={api.downloadUrl(run.id, 'zip')}>
                  <FileArchive size={12} /> .zip
                </a>
                <a className={clsx('btn-outline px-2 py-0.5 text-xs', !hasFiles && 'pointer-events-none opacity-40')} href={api.downloadUrl(run.id, 'txt')}>
                  <FileText size={12} /> .txt
                </a>
                {!active && hasFiles && (
                  <button className="btn-outline px-2 py-0.5 text-xs" onClick={() => useStudioStore.getState().openGithubPush(`run:${run.id}`)}
                    title={t('ghpush.title')}>
                    <Github size={12} /> GitHub
                  </button>
                )}
                {editRun && (
                  <a className={clsx('btn-outline px-2 py-0.5 text-xs', !changedPaths.length && 'pointer-events-none opacity-40')} href={api.downloadUrl(run.id, 'diff')}
                    title={t('panel.diffTitle')}>
                    <Braces size={12} /> .diff
                  </a>
                )}
              </div>
            </div>
            {run.error && <div className="rounded-md bg-red-400/10 px-2 py-1 text-xs text-red-200">{run.error}</div>}
            {!active && hasFiles && <CleanupPanel run={run} />}
            {editRun && (
              <div className="flex items-center gap-2 text-xs">
                <span className="chip bg-emerald-400/10 text-emerald-200"><Wrench size={11} /> {t('panel.update')}</span>
                <span className="text-sand-400">{t('panel.changedCount', { n: changedPaths.length })}</span>
                <label className="ml-auto flex cursor-pointer items-center gap-1 text-sand-400">
                  <input type="checkbox" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} className="accent-clay-500" /> {t('panel.onlyChanged')}
                </label>
              </div>
            )}
          </>
        )}
      </div>
      <div className="grid min-h-0 flex-1 grid-rows-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="grid min-h-0 grid-cols-[42%_58%] border-b border-white/[0.06]">
          <div className="min-h-0 overflow-y-auto border-r border-white/[0.06] p-1.5">
            {visibleTree && visibleTree.children?.length
              ? <TreeView node={visibleTree} depth={0} selected={selected} onSelect={setSelected} statuses={statuses} expandAll={onlyChanged} />
              : <div className="p-3 text-xs text-sand-500">{active ? t('panel.waitingPlan') : t('panel.noFiles')}</div>}
          </div>
          <div className="min-h-0 overflow-auto">
            {selected ? (
              <div className="flex h-full flex-col">
                <div className="flex items-center gap-2 border-b border-white/[0.06] px-2 py-1 text-[11px] text-sand-400">
                  <span className="truncate font-mono">{selected}</span>
                  {loadingFile && <Loader2 size={11} className="animate-spin" />}
                  {canDiff && (
                    <div className="ml-auto flex shrink-0 rounded-md border border-white/10 p-0.5">
                      {selectedStatus !== 'deleted' && (
                        <button onClick={() => setView('content')} className={clsx('rounded px-1.5', view === 'content' ? 'bg-white/10 text-sand-50' : '')}>{t('panel.content')}</button>
                      )}
                      <button onClick={() => setView('diff')} className={clsx('rounded px-1.5', view === 'diff' ? 'bg-white/10 text-sand-50' : '')}>{t('panel.diff')}</button>
                    </div>
                  )}
                </div>
                {canDiff && view === 'diff' ? (
                  <pre className="min-h-0 flex-1 overflow-auto p-2 font-mono text-[11.5px] leading-5" data-testid="diff-view">
                    {diffText.split('\n').map((line, i) => (
                      <div key={i} className={clsx(
                        line.startsWith('+') && !line.startsWith('+++') ? 'bg-emerald-500/10 text-emerald-200'
                          : line.startsWith('-') && !line.startsWith('---') ? 'bg-red-500/10 text-red-200'
                            : line.startsWith('@@') ? 'text-sky-300' : 'text-sand-300')}>{line || ' '}</div>
                    ))}
                  </pre>
                ) : (
                  <pre className="min-h-0 flex-1 overflow-auto p-2 font-mono text-[11.5px] leading-5 text-sand-100">{content}</pre>
                )}
              </div>
            ) : (
              <div className="p-3 text-xs text-sand-500">
                {runDetail?.plan ? (
                  <div className="space-y-1.5">
                    <div className="font-medium text-sand-200">{runDetail.plan.name}</div>
                    <div>{runDetail.plan.summary}</div>
                    <div>{t('panel.entry')}: <span className="font-mono text-sand-300">{runDetail.plan.entry_point || '-'}</span></div>
                    {runDetail.plan.run_instructions && <div>{t('panel.runCmd')}: <span className="font-mono text-sand-300">{runDetail.plan.run_instructions}</span></div>}
                    <div className="pt-1 text-sand-500">{t('panel.pickFile')}</div>
                  </div>
                ) : t('panel.pickFile')}
              </div>
            )}
          </div>
        </div>
        <div className="flex min-h-0 flex-col">
          <div className="flex items-center gap-2 px-3 py-1.5 text-[11px] uppercase tracking-wide text-sand-500">
            {t('panel.log', { n: runEvents.length })}
            <label className="ml-auto flex cursor-pointer items-center gap-1 normal-case tracking-normal">
              <input type="checkbox" checked={showStdout} onChange={(e) => setShowStdout(e.target.checked)} className="accent-clay-500" /> stdout
            </label>
          </div>
          <div ref={logRef} className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-2 pb-2">
            {visibleEvents.map((ev) => {
              const style = KIND_STYLE[ev.kind] ?? KIND_STYLE.info;
              const ok = eventOk(ev);
              const mono = ev.kind === 'stdout' || ev.kind === 'stderr';
              return (
                <div key={ev.id} className="flex items-start gap-2 rounded px-1 py-0.5 text-[12px] hover:bg-white/[0.03]">
                  <span className={clsx('chip mt-0.5 shrink-0', style.cls)}>{style.icon}{style.label}</span>
                  {ok !== null && (ok ? <Check size={12} className="mt-1 shrink-0 text-emerald-400" /> : <X size={12} className="mt-1 shrink-0 text-red-400" />)}
                  <span className={clsx('min-w-0 break-words', mono ? 'font-mono text-sand-400' : 'text-sand-200')}>{ev.message}</span>
                  <span className="ml-auto shrink-0 pt-0.5 text-[10px] tabular-nums text-sand-600">
                    {new Date(ev.ts).toLocaleTimeString(lang === 'en' ? 'en-GB' : 'tr-TR', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}

export function RightPanel() {
  const { rightOpen, rightTab, setRightTab, setRightOpen } = useStudioStore();
  const { t } = useI18n();
  if (!rightOpen) return null;
  return (
    <aside className="glass flex h-full min-h-0 w-full flex-col overflow-hidden rounded-2xl">
      <div className="flex items-center gap-1 border-b border-white/[0.06] px-2 py-1.5">
        <button onClick={() => setRightTab('artifacts')} className={clsx('rounded-lg px-3 py-1 text-sm', rightTab === 'artifacts' ? 'bg-white/10 text-sand-50' : 'text-sand-400 hover:text-sand-100')}>
          Artifacts
        </button>
        <button onClick={() => setRightTab('output')} className={clsx('rounded-lg px-3 py-1 text-sm', rightTab === 'output' ? 'bg-white/10 text-sand-50' : 'text-sand-400 hover:text-sand-100')}>
          {t('panel.outputTab')}
        </button>
        <button className="icon-btn ml-auto" onClick={() => setRightOpen(false)} title={t('panel.close')}><X size={15} /></button>
      </div>
      <div className="min-h-0 flex-1">{rightTab === 'artifacts' ? <ArtifactsTab /> : <OutputTab />}</div>
    </aside>
  );
}

export default RightPanel;
