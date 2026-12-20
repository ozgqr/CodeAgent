// FILE: frontend/src/components/GitHubPushModal.tsx
// "GitHub'a yükle" penceresi: yapay zekâ kullanmadan, hazır işlemle (depo oluştur → dosyaları tek commit olarak
// gönder) bir projeyi GitHub'a yükler. Kaynak: sohbete eklenen ZIP, ajan çıktısı veya uygulamanın kendisi.
import { useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle2, ExternalLink, GitMerge, Github, Loader2, Lock, RefreshCcw, Unlock } from 'lucide-react';
import clsx from 'clsx';
import { api, type GitHubPushConfirm, type GitHubPushResult, type GitHubSource, type PushMode } from '@/lib/api';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';
import { ModalShell } from '@/components/ProjectAndSettingsModals';

export function GitHubPushModal() {
  const { modal, openModal, githubPushSource, activeChatId, github, toast } = useStudioStore();
  const { t } = useI18n();
  const open = modal === 'githubPush';
  const [sources, setSources] = useState<GitHubSource[]>([]);
  const [source, setSource] = useState('');
  const [repo, setRepo] = useState('');
  const [isPrivate, setIsPrivate] = useState(true);
  const [branch, setBranch] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<GitHubPushResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<PushMode>('merge');
  const [confirm, setConfirm] = useState<GitHubPushConfirm | null>(null);

  useEffect(() => {
    if (!open) return;
    setResult(null);
    setError(null);
    setMode('merge');
    setConfirm(null);
    setBranch('');
    setMessage('');
    setLoading(true);
    api.githubSources(activeChatId).then(({ sources: list }) => {
      setSources(list);
      const first = list.find((s) => s.id === githubPushSource) ?? list[0];
      setSource(first?.id ?? '');
      setRepo(first?.name ?? '');
    }).catch((err: Error) => setError(err.message)).finally(() => setLoading(false));
  }, [open, activeChatId, githubPushSource]);

  if (!open) return null;
  const close = () => openModal(null);
  const pick = (id: string) => {
    setSource(id);
    setRepo(sources.find((s) => s.id === id)?.name ?? repo);
  };
  const push = async (confirmDelete = false) => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const res = await api.githubPush({ source, repo: repo.trim(), private: isPrivate, message: message.trim(),
        branch: branch.trim(), mode, confirm_delete: confirmDelete });
      if ('confirm_required' in res) {
        setConfirm(res);  // eşitleme dosya silecek: önce kullanıcıya göster
        return;
      }
      setConfirm(null);
      setResult(res);
      toast('success', t('ghpush.done', { repo: res.repo }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const noToken = !github?.token_set;
  return (
    <ModalShell title={t('ghpush.title')} icon={<Github size={17} className="text-clay-400" />} onClose={close}
      footer={<>
        <button className="btn-ghost" onClick={close}>{t('common.close')}</button>
        {!result && confirm && (
          <button className="btn-danger" disabled={busy} onClick={() => void push(true)} data-testid="confirm-mirror">
            {busy ? <Loader2 size={14} className="animate-spin" /> : <AlertTriangle size={14} />} {t('ghpush.confirmMirror', { n: confirm.removed_count })}
          </button>
        )}
        {!result && !confirm && (
          <button className="btn-primary" disabled={busy || loading || noToken || !source || !repo.trim()} onClick={() => void push()}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Github size={14} />} {busy ? t('ghpush.pushing') : t('ghpush.push')}
          </button>
        )}
      </>}>
      {noToken && (
        <div className="mb-3 rounded-lg border border-amber-400/20 bg-amber-400/10 px-3 py-2 text-sm text-amber-100">
          {t('ghpush.noToken')}{' '}
          <button className="underline" onClick={() => openModal('settings')}>{t('sidebar.settings')}</button>
        </div>
      )}
      {result ? (
        <div className="space-y-3">
          <div className="flex items-start gap-2 rounded-lg border border-emerald-400/20 bg-emerald-400/10 px-3 py-2 text-sm text-emerald-100">
            <CheckCircle2 size={16} className="mt-0.5 shrink-0" />
            <div>
              <div>{t('ghpush.summary', { n: result.uploaded_files, repo: result.repo, branch: result.branch })}</div>
              {result.created_repo && <div className="text-xs text-emerald-200/80">{t('ghpush.created')}</div>}
              {result.kept_count > 0 && <div className="text-xs text-emerald-200/80">{t('ghpush.keptInfo', { n: result.kept_count })}</div>}
              {result.removed_count > 0 && <div className="text-xs text-amber-200">{t('ghpush.removedInfo', { n: result.removed_count })}</div>}
            </div>
          </div>
          <a className="btn-outline inline-flex" href={result.url} target="_blank" rel="noreferrer">
            <ExternalLink size={14} /> {t('ghpush.open')}
          </a>
          {result.skipped_count > 0 && (
            <details className="text-xs text-sand-400">
              <summary className="cursor-pointer">{t('ghpush.skipped', { n: result.skipped_count })}</summary>
              <ul className="mt-1 space-y-0.5 font-mono">{result.skipped.map((s) => <li key={s}>{s}</li>)}</ul>
            </details>
          )}
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-sm text-sand-300">{t('ghpush.info')}</p>
          <div>
            <label className="label">{t('ghpush.source')}</label>
            {loading ? <div className="flex items-center gap-2 text-sm text-sand-400"><Loader2 size={14} className="animate-spin" /> {t('common.loading')}</div> : (
              <select className="input" value={source} onChange={(e) => { pick(e.target.value); setConfirm(null); }}>
                {sources.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
              </select>
            )}
          </div>
          <div>
            <label className="label">{t('ghpush.repo')}</label>
            <input className="input font-mono" value={repo} onChange={(e) => { setRepo(e.target.value); setConfirm(null); }} placeholder="proje-adi  veya  kullanici/proje-adi" />
            <p className="mt-1 text-xs text-sand-500">{t('ghpush.repoHint')}</p>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="label">{t('ghpush.visibility')}</label>
              <div className="flex gap-2">
                <button className={clsx('btn flex-1 border', isPrivate ? 'border-clay-500/60 bg-clay-500/15 text-clay-100' : 'border-white/10 text-sand-300')}
                  onClick={() => setIsPrivate(true)}><Lock size={13} /> {t('ghpush.private')}</button>
                <button className={clsx('btn flex-1 border', !isPrivate ? 'border-clay-500/60 bg-clay-500/15 text-clay-100' : 'border-white/10 text-sand-300')}
                  onClick={() => setIsPrivate(false)}><Unlock size={13} /> {t('ghpush.public')}</button>
              </div>
            </div>
            <div>
              <label className="label">{t('ghpush.branch')}</label>
              <input className="input font-mono" value={branch} onChange={(e) => { setBranch(e.target.value); setConfirm(null); }} placeholder="main" />
            </div>
          </div>
          <div>
            <label className="label">{t('ghpush.mode')}</label>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button className={clsx('rounded-lg border px-3 py-2 text-left text-sm', mode === 'merge' ? 'border-clay-500/60 bg-clay-500/15 text-clay-100' : 'border-white/10 text-sand-300')}
                onClick={() => { setMode('merge'); setConfirm(null); }} data-testid="mode-merge">
                <div className="flex items-center gap-1.5 font-medium"><GitMerge size={13} /> {t('ghpush.modeMerge')}</div>
                <div className="mt-0.5 text-xs opacity-80">{t('ghpush.modeMergeHint')}</div>
              </button>
              <button className={clsx('rounded-lg border px-3 py-2 text-left text-sm', mode === 'mirror' ? 'border-amber-400/60 bg-amber-400/10 text-amber-100' : 'border-white/10 text-sand-300')}
                onClick={() => { setMode('mirror'); setConfirm(null); }} data-testid="mode-mirror">
                <div className="flex items-center gap-1.5 font-medium"><RefreshCcw size={13} /> {t('ghpush.modeMirror')}</div>
                <div className="mt-0.5 text-xs opacity-80">{t('ghpush.modeMirrorHint')}</div>
              </button>
            </div>
          </div>
          {confirm && (
            <div className="rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm text-amber-100" data-testid="mirror-warning">
              <div className="flex items-center gap-1.5 font-medium"><AlertTriangle size={14} /> {t('ghpush.confirmTitle', { n: confirm.removed_count, repo: confirm.repo, branch: confirm.branch })}</div>
              <ul className="mt-1 max-h-32 overflow-y-auto font-mono text-xs">{confirm.removed.map((f) => <li key={f}>− {f}</li>)}</ul>
              {confirm.removed_count > confirm.removed.length && <div className="text-xs">… +{confirm.removed_count - confirm.removed.length}</div>}
              <div className="mt-1 text-xs opacity-80">{t('ghpush.confirmHint')}</div>
            </div>
          )}
          <div>
            <label className="label">{t('ghpush.message')}</label>
            <input className="input" value={message} onChange={(e) => setMessage(e.target.value)} placeholder="CodeAgent: proje yüklendi" />
          </div>
          {error && <div className="rounded-lg bg-red-400/10 px-3 py-2 text-sm text-red-200">{error}</div>}
          <p className="text-xs text-sand-500">{t('ghpush.safety')}</p>
        </div>
      )}
    </ModalShell>
  );
}
