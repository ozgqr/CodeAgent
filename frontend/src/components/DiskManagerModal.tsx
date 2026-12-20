// FILE: frontend/src/components/DiskManagerModal.tsx
// "Disk / Yüklenen Dosyalar": workspace/uploads altındaki yüklemeleri listeler, tek tek veya toplu siler.
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { AlertTriangle, ChevronDown, FileText, FolderArchive, HardDrive, Loader2, RefreshCw, Trash2, X, Github } from 'lucide-react';
import { formatBytes, type UploadInfo } from '@/lib/api';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';

function formatDate(iso: string | null, lang = 'tr'): string {
  if (!iso) return '-';
  try {
    return new Date(iso).toLocaleString(lang === 'en' ? 'en-GB' : 'tr-TR', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  } catch {
    return iso;
  }
}

function UploadRow({ item }: { item: UploadInfo }) {
  const { t, lang } = useI18n();
  const deleteUpload = useStudioStore((s) => s.deleteUpload);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const archive = item.type === 'archive';
  const remove = async () => {
    setBusy(true);
    await deleteUpload(item.upload_id);
    setBusy(false);
    setConfirm(false);
  };
  return (
    <div className="rounded-xl border border-white/[0.07] bg-white/[0.02]">
      <div className="flex items-center gap-3 px-3 py-2.5">
        <div className={clsx('flex h-8 w-8 shrink-0 items-center justify-center rounded-lg', archive ? 'bg-clay-500/15 text-clay-300' : 'bg-white/[0.06] text-sand-300')}>
          {archive ? <FolderArchive size={16} /> : <FileText size={16} />}
        </div>
        <button className="min-w-0 flex-1 text-left" onClick={() => setOpen(!open)}>
          <div className="flex items-center gap-1.5 text-sm text-sand-100">
            <span className="truncate">{item.name}</span>
            <ChevronDown size={12} className={clsx('shrink-0 text-sand-500 transition-transform', open && 'rotate-180')} />
          </div>
          <div className="text-xs text-sand-500">
            {formatDate(item.created_at, lang)} · {t('sidebar.fileCount', { n: item.file_count })} · <span className="tabular-nums text-sand-300">{formatBytes(item.disk_size)}</span>
          </div>
        </button>
        {busy ? <Loader2 size={15} className="animate-spin text-sand-400" /> : confirm ? (
          <div className="flex shrink-0 items-center gap-1">
            <span className="text-xs text-sand-400">{t('disk.confirmOne')}</span>
            <button className="btn bg-red-500/80 px-2 py-0.5 text-xs text-white hover:bg-red-500" onClick={remove}>{t('disk.yesDelete')}</button>
            <button className="icon-btn" onClick={() => setConfirm(false)} title={t('common.cancel')}><X size={13} /></button>
          </div>
        ) : (
          <div className="flex shrink-0 gap-1">
            <button className="btn-outline px-2 py-1 text-xs" onClick={() => useStudioStore.getState().openGithubPush(`upload:${item.upload_id}`)}
              title={t('ghpush.title')}><Github size={13} /> GitHub</button>
            <button className="btn-danger px-2 py-1 text-xs" onClick={() => setConfirm(true)}><Trash2 size={13} /> {t('common.delete')}</button>
          </div>
        )}
      </div>
      {open && (
        <div className="space-y-1 border-t border-white/[0.06] px-3 py-2 text-xs text-sand-400">
          <div>Kimlik: <span className="font-mono text-sand-300">{item.upload_id}</span></div>
          <div>{t('disk.detail', { readable: item.readable_count, lines: item.total_lines.toLocaleString(lang === 'en' ? 'en-US' : 'tr-TR'), size: formatBytes(item.original_size) })}</div>
          {item.entry_points.length > 0 && <div>{t('disk.entryPoints')}: <span className="font-mono text-sand-300">{item.entry_points.join(', ')}</span></div>}
          {item.manifests.length > 0 && <div>{t('disk.manifests')}: <span className="font-mono text-sand-300">{item.manifests.join(', ')}</span></div>}
          {item.warnings.map((w, i) => (
            <div key={i} className="flex items-start gap-1.5 text-amber-200/80"><AlertTriangle size={11} className="mt-0.5 shrink-0" />{w}</div>
          ))}
        </div>
      )}
    </div>
  );
}

export function DiskManagerModal() {
  const { t } = useI18n();
  const { modal, openModal, uploads, uploadsLoading, refreshUploads, clearUploads, settings } = useStudioStore();
  const [confirmAll, setConfirmAll] = useState(false);
  const [clearing, setClearing] = useState(false);
  const open = modal === 'disk';

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && openModal(null);
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, openModal]);
  useEffect(() => { if (!open) setConfirmAll(false); }, [open]);

  if (!open) return null;
  const items = uploads?.items ?? [];
  const clearAll = async () => {
    setClearing(true);
    await clearUploads();
    setClearing(false);
    setConfirmAll(false);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm" onMouseDown={(e) => e.target === e.currentTarget && openModal(null)}>
      <div className="glass-strong flex max-h-[85vh] w-full max-w-2xl flex-col rounded-2xl animate-fade-in">
        <div className="flex items-center gap-2 border-b border-white/[0.06] px-5 py-3.5">
          <HardDrive size={17} className="text-clay-400" />
          <h2 className="font-medium text-sand-50">{t('sidebar.disk')}</h2>
          <button className="icon-btn ml-auto" onClick={() => void refreshUploads()} title="Yenile">
            <RefreshCw size={14} className={clsx(uploadsLoading && 'animate-spin')} />
          </button>
          <button className="icon-btn" onClick={() => openModal(null)}><X size={16} /></button>
        </div>
        <div className="flex items-center gap-3 border-b border-white/[0.06] px-5 py-3">
          <div className="min-w-0 flex-1">
            <div className="text-lg font-medium tabular-nums text-sand-50" data-testid="disk-total">
              {uploads ? t('disk.total', { count: uploads.count, files: uploads.total_files, size: formatBytes(uploads.total_size) }) : '…'}
            </div>
            <div className="truncate font-mono text-[11px] text-sand-500" title={uploads?.root}>{uploads?.root}</div>
          </div>
          {confirmAll ? (
            <div className="flex shrink-0 items-center gap-1.5">
              <span className="text-xs text-sand-300">{t('disk.confirmAll')}</span>
              <button className="btn bg-red-500/80 px-2.5 py-1 text-xs text-white hover:bg-red-500" disabled={clearing} onClick={clearAll}>
                {clearing && <Loader2 size={12} className="animate-spin" />} {t('disk.yesClear')}
              </button>
              <button className="icon-btn" onClick={() => setConfirmAll(false)}><X size={13} /></button>
            </div>
          ) : (
            <button className="btn-outline shrink-0 border-red-400/30 text-red-200 hover:bg-red-500/10" disabled={!items.length} onClick={() => setConfirmAll(true)}>
              <Trash2 size={14} /> {t('disk.clearAll')}
            </button>
          )}
        </div>
        <div className="min-h-0 flex-1 space-y-2 overflow-y-auto px-5 py-4">
          {uploadsLoading && !uploads && <div className="flex items-center gap-2 text-sm text-sand-400"><Loader2 size={14} className="animate-spin" /> {t('common.loading')}</div>}
          {items.map((item) => <UploadRow key={item.upload_id} item={item} />)}
          {uploads && !items.length && (
            <div className="rounded-xl border border-dashed border-white/10 p-6 text-center text-sm text-sand-500">
              {t('disk.empty')}
            </div>
          )}
        </div>
        <div className="border-t border-white/[0.06] px-5 py-2.5 text-[11px] leading-5 text-sand-500">
          {t('disk.footer', { max: settings?.max_upload_mb ?? 100 })}
        </div>
      </div>
    </div>
  );
}

export default DiskManagerModal;
