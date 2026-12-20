// FILE: frontend/src/components/ProjectAndSettingsModals.tsx
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import clsx from 'clsx';
import {
  AlertTriangle, Bell, CheckCircle2, ChevronDown, Cpu, FolderKanban, Github, KeyRound, Languages, Loader2, Mail,
  MonitorSmartphone, Plug, Power, RefreshCw, Rocket, Send, Settings2, ShieldAlert, Trash2, Upload, X, Smartphone, Copy,
  Eye, EyeOff,
} from 'lucide-react';
import { api, formatBytes, type AccessInfo, type ProjectFile, type SettingsUpdate } from '@/lib/api';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';

export function ModalShell({ title, icon, onClose, children, footer, wide }: {
  title: string; icon: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; wide?: boolean;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={clsx('glass-strong flex max-h-[90vh] w-full flex-col rounded-2xl animate-fade-in', wide ? 'max-w-3xl' : 'max-w-xl')}>
        <div className="flex items-center gap-2 border-b border-white/[0.06] px-5 py-3.5">
          {icon}
          <h2 className="font-medium text-sand-50">{title}</h2>
          <button className="icon-btn ml-auto" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
        {footer && <div className="flex items-center justify-end gap-2 border-t border-white/[0.06] px-5 py-3">{footer}</div>}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Proje modalı
// ---------------------------------------------------------------------------

export function ProjectModal() {
  const { modal, editingProjectId, projects, openModal, saveProject, deleteProject, refreshProjects, toast, setProjectFilter, settings } = useStudioStore();
  const maxMb = settings?.max_upload_mb ?? 100;
  const project = projects.find((p) => p.id === editingProjectId) ?? null;
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [instructions, setInstructions] = useState('');
  const [files, setFiles] = useState<ProjectFile[]>([]);
  const [uploading, setUploading] = useState<{ name: string; pct: number; processing: boolean }[]>([]);
  const [saving, setSaving] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const open = modal === 'project';

  useEffect(() => {
    if (!open) return;
    setName(project?.name ?? '');
    setDescription(project?.description ?? '');
    setInstructions(project?.custom_instructions ?? '');
    setFiles([]);
    if (project) api.listProjectFiles(project.id).then(setFiles).catch((e: Error) => toast('error', e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, editingProjectId]);

  const close = useCallback(() => openModal(null), [openModal]);
  if (!open) return null;

  const save = async () => {
    setSaving(true);
    const saved = await saveProject(project?.id ?? null, { name: name.trim(), description, custom_instructions: instructions });
    setSaving(false);
    if (saved && !project) {
      setProjectFilter(saved.id);
      openModal('project', saved.id);
    }
  };

  const upload = async (list: FileList | null) => {
    if (!project || !list?.length) return;
    for (const file of Array.from(list)) {
      if (file.size > maxMb * 1024 * 1024) {
        toast('error', `${file.name}: ${formatBytes(file.size)} — ${maxMb} MB sınırını aşıyor.`);
        continue;
      }
      setUploading((u) => [...u, { name: file.name, pct: 0, processing: false }]);
      try {
        const rec = await api.uploadProjectFile(project.id, file, (p) => {
          setUploading((u) => u.map((x) => (x.name === file.name
            ? { ...x, pct: p.total ? Math.round((p.loaded / p.total) * 100) : 0, processing: p.phase === 'processing' } : x)));
        });
        setFiles((f) => [rec, ...f]);
        if (rec.status === 'error') toast('error', `${file.name}: ${rec.error}`);
      } catch (err) {
        toast('error', `${file.name}: ${(err as Error).message}`);
      } finally {
        setUploading((u) => u.filter((x) => x.name !== file.name));
      }
    }
    void refreshProjects();
    if (inputRef.current) inputRef.current.value = '';
  };

  const removeFile = async (id: number) => {
    if (!project) return;
    try {
      await api.deleteProjectFile(project.id, id);
      setFiles((f) => f.filter((x) => x.id !== id));
      void refreshProjects();
    } catch (err) {
      toast('error', (err as Error).message);
    }
  };

  return (
    <ModalShell title={project ? `Proje: ${project.name}` : 'Yeni proje'} icon={<FolderKanban size={17} className="text-clay-400" />} onClose={close} wide
      footer={<>
        {project && <button className="btn-danger mr-auto" onClick={() => { if (confirm('Proje ve bilgi tabanı silinsin mi?')) void deleteProject(project.id); }}>
          <Trash2 size={14} /> Projeyi sil</button>}
        <button className="btn-ghost" onClick={close}>Kapat</button>
        <button className="btn-primary" disabled={!name.trim() || saving} onClick={save}>
          {saving && <Loader2 size={14} className="animate-spin" />}{project ? 'Kaydet' : 'Oluştur'}
        </button>
      </>}>
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-3">
          <div><label className="label">Proje adı</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="ör. Tez çalışması" /></div>
          <div><label className="label">Açıklama</label><input className="input" value={description} onChange={(e) => setDescription(e.target.value)} /></div>
          <div>
            <label className="label">Özel talimatlar (Custom Instructions)</label>
            <textarea className="input min-h-[180px]" value={instructions} onChange={(e) => setInstructions(e.target.value)}
              placeholder="Bu projedeki tüm sohbetlerde modelin uyması gereken talimatlar…" />
          </div>
        </div>
        <div>
          <label className="label">Kalıcı bilgi tabanı (RAG)</label>
          {!project ? (
            <div className="rounded-xl border border-dashed border-white/10 p-6 text-center text-sm text-sand-500">Dosya yüklemek için önce projeyi oluşturun.</div>
          ) : (
            <>
              <div
                onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
                onDragLeave={() => setDragOver(false)}
                onDrop={(e) => { e.preventDefault(); setDragOver(false); void upload(e.dataTransfer.files); }}
                onClick={() => inputRef.current?.click()}
                className={clsx('cursor-pointer rounded-xl border border-dashed p-5 text-center text-sm transition-colors',
                  dragOver ? 'border-clay-500/60 bg-clay-500/10' : 'border-white/15 hover:bg-white/[0.03]')}>
                <Upload size={20} className="mx-auto mb-2 text-clay-400" />
                <div className="text-sand-200">Dosyaları sürükleyin veya seçin</div>
                <div className="mt-1 text-xs text-sand-500">Kod/metin (60+ uzantı), PDF, DOCX, XLSX, CSV, IPYNB, ZIP, görsel (OCR) · en fazla {maxMb} MB</div>
                <input ref={inputRef} type="file" multiple hidden onChange={(e) => void upload(e.target.files)} />
              </div>
              <div className="mt-3 max-h-64 space-y-1 overflow-y-auto">
                {uploading.map((u) => (
                  <div key={u.name} className="rounded-lg bg-white/[0.03] px-3 py-2 text-sm text-sand-300">
                    <div className="flex items-center gap-2">
                      <Loader2 size={14} className="animate-spin text-clay-400" /> <span className="truncate">{u.name}</span>
                      <span className="ml-auto text-xs text-sand-500">{u.processing ? 'ayrıştırılıyor ve indeksleniyor…' : `yükleniyor %${u.pct}`}</span>
                    </div>
                    <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-white/10">
                      <div className={clsx('h-full rounded-full bg-clay-500 transition-all', u.processing && 'animate-pulse2')} style={{ width: `${u.processing ? 100 : Math.max(3, u.pct)}%` }} />
                    </div>
                  </div>
                ))}
                {files.map((f) => (
                  <div key={f.id} className="group flex items-center gap-2 rounded-lg bg-white/[0.03] px-3 py-2 text-sm">
                    {f.status === 'ready' ? <CheckCircle2 size={14} className="shrink-0 text-emerald-400" /> : f.status === 'error'
                      ? <AlertTriangle size={14} className="shrink-0 text-red-400" /> : <Loader2 size={14} className="shrink-0 animate-spin" />}
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sand-100">{f.filename}</div>
                      <div className="truncate text-xs text-sand-500" title={f.error ?? ''}>
                        {formatBytes(f.size_bytes)} · {f.chunk_count} parça · {f.token_count} token{f.error ? ` · ${f.error}` : ''}
                      </div>
                    </div>
                    <button className="icon-btn opacity-0 group-hover:opacity-100" onClick={() => removeFile(f.id)} title="Sil"><Trash2 size={13} /></button>
                  </div>
                ))}
                {!files.length && !uploading.length && <div className="py-3 text-center text-xs text-sand-500">Henüz dosya yok.</div>}
              </div>
            </>
          )}
        </div>
      </div>
    </ModalShell>
  );
}

// ---------------------------------------------------------------------------
// MCP modalı
// ---------------------------------------------------------------------------

const MCP_EXAMPLE = `{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:/Users/kullanici/Belgeler"]
    }
  }
}`;

export function McpModal() {
  const { modal, openModal, mcpServers, addMcp, toggleMcp, restartMcp, deleteMcp, refreshMcp } = useStudioStore();
  const [config, setConfig] = useState('');
  const [busy, setBusy] = useState<number | 'add' | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);
  const open = modal === 'mcp';
  useEffect(() => { if (open) void refreshMcp(); }, [open, refreshMcp]);
  const close = useCallback(() => openModal(null), [openModal]);
  if (!open) return null;

  const run = async (id: number | 'add', fn: () => Promise<unknown>) => {
    setBusy(id);
    try { await fn(); } finally { setBusy(null); }
  };

  return (
    <ModalShell title="Connectors & MCP" icon={<Plug size={17} className="text-clay-400" />} onClose={close} wide>
      <div className="space-y-4">
        <div>
          <label className="label">MCP yapılandırması (JSON)</label>
          <textarea className="input min-h-[150px] font-mono text-[12.5px]" value={config} onChange={(e) => setConfig(e.target.value)} placeholder={MCP_EXAMPLE} spellCheck={false} />
          <div className="mt-2 flex items-center justify-between gap-2">
            <p className="text-xs text-sand-500">Claude Desktop / CodeAgent biçimi desteklenir. Sunucular backend tarafından alt süreç olarak başlatılır (stdio).</p>
            <button className="btn-primary shrink-0" disabled={!config.trim() || busy === 'add'}
              onClick={() => run('add', async () => { if (await addMcp(config)) setConfig(''); })}>
              {busy === 'add' ? <Loader2 size={14} className="animate-spin" /> : <Plug size={14} />} Ekle ve bağlan
            </button>
          </div>
        </div>
        <div>
          <label className="label">Bağlı sunucular</label>
          <div className="space-y-2">
            {mcpServers.map((s) => (
              <div key={s.id} className="rounded-xl border border-white/[0.07] bg-white/[0.02]">
                <div className="flex items-center gap-3 px-3 py-2.5">
                  <span className={clsx('h-2 w-2 shrink-0 rounded-full', s.status === 'running' ? 'bg-emerald-400' : s.status === 'error' ? 'bg-red-400' : 'bg-sand-500')} />
                  <button className="min-w-0 flex-1 text-left" onClick={() => setExpanded(expanded === s.id ? null : s.id)}>
                    <div className="flex items-center gap-2 text-sm text-sand-100">
                      {s.name}
                      <span className="text-xs text-sand-500">{s.status === 'running' ? `${s.tools.length} araç` : s.status}</span>
                      <ChevronDown size={12} className={clsx('text-sand-500 transition-transform', expanded === s.id && 'rotate-180')} />
                    </div>
                    <div className="truncate font-mono text-[11px] text-sand-500">{s.command} {s.args.join(' ')}</div>
                  </button>
                  {busy === s.id ? <Loader2 size={15} className="animate-spin text-sand-400" /> : (
                    <>
                      <button className={clsx('icon-btn', s.enabled && 'text-emerald-400')} title={s.enabled ? 'Pasif yap' : 'Aktif yap'}
                        onClick={() => run(s.id, () => toggleMcp(s.id, !s.enabled))}><Power size={14} /></button>
                      <button className="icon-btn" title="Yeniden başlat" onClick={() => run(s.id, () => restartMcp(s.id))}><RefreshCw size={14} /></button>
                      <button className="icon-btn" title="Sil" onClick={() => run(s.id, () => deleteMcp(s.id))}><Trash2 size={14} /></button>
                    </>
                  )}
                </div>
                {s.error && <div className="mx-3 mb-2 rounded-md bg-red-400/10 px-2 py-1 text-xs text-red-200">{s.error}</div>}
                {expanded === s.id && (
                  <div className="space-y-1 border-t border-white/[0.06] px-3 py-2">
                    {s.tools.length ? s.tools.map((t) => (
                      <div key={t.name} className="text-xs"><span className="font-mono text-clay-300">{t.name}</span>
                        <span className="text-sand-400"> — {t.description || 'açıklama yok'}</span></div>
                    )) : <div className="text-xs text-sand-500">Araç yok (sunucu çalışmıyor olabilir).</div>}
                  </div>
                )}
              </div>
            ))}
            {!mcpServers.length && <div className="rounded-xl border border-dashed border-white/10 p-5 text-center text-sm text-sand-500">Henüz MCP sunucusu eklenmedi.</div>}
          </div>
        </div>
      </div>
    </ModalShell>
  );
}

// ---------------------------------------------------------------------------
// Ayarlar & E-posta modalı
// ---------------------------------------------------------------------------

/** Ayarlar → Telefon erişimi: LAN modu durumu, telefon adresi ve erişim belirteci. */
function PhoneAccessTab() {
  const { toast } = useStudioStore();
  const { t } = useI18n();
  const [info, setInfo] = useState<AccessInfo | null>(null);
  const [show, setShow] = useState(false);
  const [custom, setCustom] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.accessStatus().then(setInfo).catch((err: Error) => toast('error', err.message));
  }, [toast]);

  const update = async (body: { token?: string; regenerate?: boolean }) => {
    if (body.regenerate && !confirm(t('phone.confirmRegen'))) return;
    setBusy(true);
    try {
      const res = await api.accessSetToken(body);
      setInfo(res);
      setCustom('');
      setShow(true);
      toast('success', t('phone.saved'));
    } catch (err) {
      toast('error', (err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast('success', t('chat.copied'));
    } catch { /* izin yok */ }
  };

  if (!info) return <div className="flex items-center gap-2 text-sm text-sand-400"><Loader2 size={14} className="animate-spin" /> {t('common.loading')}</div>;
  return (
    <div className="space-y-4">
      <div className={clsx('flex items-start gap-2 rounded-lg border px-3 py-2 text-sm',
        info.protected ? 'border-emerald-400/20 bg-emerald-400/[0.06] text-emerald-100' : 'border-white/10 bg-white/[0.03] text-sand-200')}>
        <Smartphone size={15} className="mt-0.5 shrink-0" />
        <div>
          <div className="font-medium">{info.protected ? t('phone.on') : t('phone.off')}</div>
          <div className="text-xs opacity-80">{info.protected ? t('phone.onHint') : t('phone.offHint')}</div>
        </div>
      </div>
      <div>
        <label className="label">{t('phone.url')}</label>
        {info.phone_urls.length ? info.phone_urls.map((u) => (
          <div key={u} className="flex items-center gap-2">
            <code className="input flex-1 font-mono text-[13px]">{u}</code>
            <button className="btn-outline shrink-0" onClick={() => void copy(u)}><Copy size={13} /></button>
          </div>
        )) : <p className="text-sm text-sand-400">{t('phone.noIp')}</p>}
      </div>
      <div>
        <label className="label">{t('phone.token')}</label>
        {info.local ? (
          <div className="flex items-center gap-2">
            <code className="input flex-1 font-mono text-[13px]" data-testid="access-token">
              {info.token_set ? (show ? info.token : info.token_masked) : t('phone.noToken')}
            </code>
            {info.token_set && (
              <>
                <button className="btn-outline shrink-0" onClick={() => setShow(!show)} title={show ? t('phone.hide') : t('phone.show')}>
                  {show ? <EyeOff size={13} /> : <Eye size={13} />}
                </button>
                <button className="btn-outline shrink-0" onClick={() => void copy(info.token)} title={t('common.copy')}><Copy size={13} /></button>
              </>
            )}
          </div>
        ) : <p className="text-sm text-sand-400">{t('phone.remote')} ({info.token_masked})</p>}
        {info.token_source === 'env' && <p className="mt-1 text-xs text-amber-200">{t('phone.envNote')}</p>}
      </div>
      {info.local && (
        <>
          <div className="flex flex-wrap gap-2">
            <button className="btn-outline" disabled={busy} onClick={() => void update({ regenerate: true })}>
              {busy ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} {info.token_set ? t('phone.regenerate') : t('phone.generate')}
            </button>
          </div>
          <div>
            <label className="label">{t('phone.custom')}</label>
            <div className="flex gap-2">
              <input className="input font-mono" type="text" autoComplete="off" value={custom} maxLength={128}
                onChange={(e) => setCustom(e.target.value.replace(/[\s"]/g, ''))} placeholder={t('phone.customPh')} />
              <button className="btn-primary shrink-0" disabled={busy || custom.length < 8} onClick={() => void update({ token: custom })}>{t('common.save')}</button>
            </div>
            <p className="mt-1 text-xs text-sand-500">{t('phone.customHint')}</p>
          </div>
        </>
      )}
      <p className="text-xs text-sand-500">{t('phone.howto')}</p>
    </div>
  );
}

type SettingsTab = 'model' | 'email' | 'github' | 'phone' | 'ui';

export function SettingsModal() {
  const { modal, openModal, settings, saveSettings, toast, github, githubBusy, testGithub, refreshGithub, layoutMode, setLayoutMode, setLanguage } = useStudioStore();
  const { t, lang } = useI18n();
  const [tab, setTab] = useState<SettingsTab>('model');
  const [form, setForm] = useState<SettingsUpdate>({});
  const [apiKey, setApiKey] = useState('');
  const [smtpPassword, setSmtpPassword] = useState('');
  const [ghToken, setGhToken] = useState('');
  const [customModel, setCustomModel] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<'' | 'mail' | 'llm' | 'ntfy'>('');
  const open = modal === 'settings';

  useEffect(() => {
    if (!open || !settings) return;
    const {
      api_key_set: _a, api_key_masked: _b, available_models: models, smtp_password_set: _c, github_token_set: _d,
      github_token_masked: _e, max_upload_mb: _f, attach_char_budget: _g, ...rest
    } = settings;
    void _a; void _b; void _c; void _d; void _e; void _f; void _g;
    setForm(rest);
    setApiKey('');
    setSmtpPassword('');
    setGhToken('');
    setCustomModel(!models.some((m) => m.id === settings.model));
    void refreshGithub();
  }, [open, settings, refreshGithub]);

  const close = useCallback(() => openModal(null), [openModal]);
  if (!open || !settings) return null;
  const set = <K extends keyof SettingsUpdate>(k: K, v: SettingsUpdate[K]) => setForm((f) => ({ ...f, [k]: v }));
  const payload = (): SettingsUpdate => ({
    ...form,
    ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
    ...(smtpPassword.trim() ? { smtp_password: smtpPassword.trim() } : {}),
    ...(ghToken.trim() ? { github_token: ghToken.trim() } : {}),
  });

  const save = async (closeAfter: boolean) => {
    setSaving(true);
    const body = payload();
    const ok = await saveSettings(body);
    setSaving(false);
    if (ok) {
      if (body.language && body.language !== lang) void setLanguage(body.language);
      setApiKey('');
      setSmtpPassword('');
      setGhToken('');
      if (closeAfter) close();
    }
    return ok;
  };

  const runTest = async (kind: 'mail' | 'llm' | 'ntfy') => {
    setTesting(kind);
    try {
      if (!(await save(false))) return;
      const res = kind === 'mail' ? await api.testEmail() : kind === 'ntfy' ? await api.testNtfy() : await api.testLlm({});
      toast(res.ok ? 'success' : 'error', res.message);
    } catch (err) {
      toast('error', (err as Error).message);
    } finally {
      setTesting('');
    }
  };

  const saveAndTestGithub = async () => {
    if (ghToken.trim() && !(await save(false))) return;
    await testGithub();
  };

  const tabs: { id: SettingsTab; icon: ReactNode; label: string }[] = [
    { id: 'model', icon: <Cpu size={14} />, label: t('settings.tabModel') },
    { id: 'email', icon: <Mail size={14} />, label: t('settings.tabEmail') },
    { id: 'github', icon: <Github size={14} />, label: 'GitHub' },
    { id: 'phone', icon: <Smartphone size={14} />, label: t('settings.tabPhone') },
    { id: 'ui', icon: <Languages size={14} />, label: t('settings.tabUi') },
  ];
  const ghState = !github?.token_set ? 'none' : github.connected ? 'ok' : 'bad';

  return (
    <ModalShell title={t('settings.title')} icon={<Settings2 size={17} className="text-clay-400" />} onClose={close}
      footer={<>
        <button className="btn-ghost" onClick={close}>{t('common.cancel')}</button>
        <button className="btn-primary" disabled={saving} onClick={() => save(true)}>{saving && <Loader2 size={14} className="animate-spin" />}{t('common.save')}</button>
      </>}>
      <div className="mb-4 grid grid-cols-2 gap-0.5 rounded-xl border border-white/10 p-0.5 sm:grid-cols-5">
        {tabs.map((x) => (
          <button key={x.id} onClick={() => setTab(x.id)}
            className={clsx('flex items-center justify-center gap-1.5 rounded-lg py-1.5 text-sm', tab === x.id ? 'bg-white/10 text-sand-50' : 'text-sand-400')}>
            {x.icon} {x.label}
          </button>
        ))}
      </div>
      {tab === 'model' && (
        <div className="space-y-3">
          <div>
            <label className="label">{t('settings.apiKey')}</label>
            <div className="relative">
              <KeyRound size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-sand-500" />
              <input className="input pl-9" type="password" autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)}
                placeholder={settings.api_key_set ? `${t('settings.saved')}: ${settings.api_key_masked} (${t('settings.typeToChange')})` : 'nvapi-…'} />
            </div>
          </div>
          <div><label className="label">{t('settings.baseUrl')}</label>
            <input className="input font-mono text-[13px]" value={form.base_url ?? ''} onChange={(e) => set('base_url', e.target.value)} /></div>
          <div>
            <label className="label">{t('settings.model')}</label>
            {customModel ? (
              <div className="flex gap-2">
                <input className="input font-mono text-[13px]" value={form.model ?? ''} onChange={(e) => set('model', e.target.value)} placeholder="provider/model-name" />
                <button className="btn-outline shrink-0" onClick={() => { setCustomModel(false); set('model', settings.available_models[0]?.id); }}>{t('settings.pickFromList')}</button>
              </div>
            ) : (
              <select className="input" value={form.model ?? ''} onChange={(e) => e.target.value === '__custom' ? setCustomModel(true) : set('model', e.target.value)}>
                {settings.available_models.map((m) => <option key={m.id} value={m.id}>{m.label} — {m.id}</option>)}
                <option value="__custom">{t('settings.customModel')}</option>
              </select>
            )}
          </div>
          <div className="grid grid-cols-3 gap-3">
            <div><label className="label">{t('settings.temperature')}</label>
              <input className="input" type="number" min={0} max={2} step={0.05} value={form.temperature ?? 0.6} onChange={(e) => set('temperature', Number(e.target.value))} /></div>
            <div><label className="label">{t('settings.maxTokens')}</label>
              <input className="input" type="number" min={64} step={256} value={form.max_tokens ?? 4096} onChange={(e) => set('max_tokens', Number(e.target.value))} /></div>
            <div><label className="label">{t('settings.chunkBudget')}</label>
              <input className="input" type="number" min={4000} step={1000} value={form.chunk_token_budget ?? 15000} onChange={(e) => set('chunk_token_budget', Number(e.target.value))} /></div>
          </div>
          <label className="flex items-center gap-2 text-sm text-sand-200">
            <input type="checkbox" className="accent-clay-500" checked={!!form.strict_mode} onChange={(e) => set('strict_mode', e.target.checked)} />
            {t('settings.strictDefault')}
          </label>
          <div className="flex flex-wrap gap-2">
            <button className="btn-outline" disabled={testing !== ''} onClick={() => void runTest('llm')}>
              {testing === 'llm' ? <Loader2 size={14} className="animate-spin" /> : <Plug size={14} />} {t('settings.testLlm')}
            </button>
            <button className="btn-ghost" onClick={() => openModal('wizard')}><Rocket size={14} /> {t('settings.openWizard')}</button>
          </div>
        </div>
      )}
      {tab === 'email' && (
        <div className="space-y-3">
          <div className="rounded-lg border border-sky-400/20 bg-sky-400/[0.06] px-3 py-2 text-xs leading-5 text-sky-100">{t('settings.gmailHint')}</div>
          <div className="grid grid-cols-[1fr_100px_auto] items-end gap-3">
            <div><label className="label">{t('settings.smtpHost')}</label><input className="input" value={form.smtp_host ?? ''} onChange={(e) => set('smtp_host', e.target.value)} /></div>
            <div><label className="label">Port</label><input className="input" type="number" value={form.smtp_port ?? 587} onChange={(e) => set('smtp_port', Number(e.target.value))} /></div>
            <label className="mb-2 flex items-center gap-1.5 text-sm text-sand-200">
              <input type="checkbox" className="accent-clay-500" checked={!!form.smtp_use_tls} onChange={(e) => set('smtp_use_tls', e.target.checked)} /> STARTTLS
            </label>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div><label className="label">{t('settings.smtpUser')}</label>
              <input className="input" type="email" value={form.smtp_user ?? ''} onChange={(e) => { set('smtp_user', e.target.value); set('smtp_from', e.target.value); }} placeholder="you@gmail.com" /></div>
            <div><label className="label">{t('settings.smtpPassword')}</label>
              <input className="input" type="password" autoComplete="new-password" value={smtpPassword} onChange={(e) => setSmtpPassword(e.target.value)}
                placeholder={settings.smtp_password_set ? `${t('settings.saved')} (${t('settings.typeToChange')})` : 'abcd efgh ijkl mnop'} /></div>
          </div>
          <div><label className="label">{t('settings.smtpTo')}</label>
            <input className="input" type="email" value={form.smtp_to ?? ''} onChange={(e) => set('smtp_to', e.target.value)} placeholder="notify@example.com" /></div>
          <label className="flex items-center gap-2 text-sm text-sand-200">
            <input type="checkbox" className="accent-clay-500" checked={!!form.email_on_complete} onChange={(e) => set('email_on_complete', e.target.checked)} />
            {t('settings.emailDefault')}
          </label>
          <button className="btn-outline" disabled={testing !== ''} onClick={() => void runTest('mail')}>
            {testing === 'mail' ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />} {t('settings.testMail')}
          </button>
          <div className="border-t border-white/[0.06] pt-3">
            <label className="label"><Bell size={12} className="mr-1 inline" />ntfy.sh {t('settings.ntfyTopic')}</label>
            <div className="flex gap-2">
              <input className="input font-mono" value={form.ntfy_topic ?? ''} maxLength={64}
                onChange={(e) => set('ntfy_topic', e.target.value.replace(/[^A-Za-z0-9_-]/g, ''))} placeholder="codeagent-gizli-konu-123" />
              <button className="btn-outline shrink-0" disabled={testing !== '' || !form.ntfy_topic} onClick={() => void runTest('ntfy')}>
                {testing === 'ntfy' ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />} {t('common.test')}
              </button>
            </div>
            <p className="mt-1 text-xs text-sand-500">{t('settings.ntfyHint')}</p>
          </div>
        </div>
      )}
      {tab === 'github' && (
        <div className="space-y-3">
          <div className="rounded-lg border border-emerald-400/20 bg-emerald-400/[0.06] px-3 py-2 text-xs leading-5 text-emerald-100">{t('github.info')}</div>
          <div>
            <label className="label">GitHub token</label>
            <div className="relative">
              <KeyRound size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-sand-500" />
              <input className="input pl-9" type="password" autoComplete="off" value={ghToken} onChange={(e) => setGhToken(e.target.value)}
                placeholder={settings.github_token_set ? `${t('settings.saved')}: ${settings.github_token_masked} (${t('settings.typeToChange')})` : 'ghp_… / github_pat_…'} />
            </div>
            <p className="mt-1 text-xs text-sand-500">{t('github.tokenHint')}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button className="btn-primary" disabled={githubBusy || saving || (!ghToken.trim() && !settings.github_token_set)} onClick={() => void saveAndTestGithub()}>
              {githubBusy ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} {t('github.saveTest')}
            </button>
            {settings.github_token_set && (
              <button className="btn-danger" onClick={async () => { if (confirm(t('github.confirmRemove'))) await saveSettings({ clear_github_token: true }); }}>
                <Trash2 size={14} /> {t('github.remove')}
              </button>
            )}
          </div>
          <div className="space-y-1.5 rounded-lg border border-white/10 p-3 text-sm">
            <div className="flex items-center gap-2">
              <span className={clsx('h-2.5 w-2.5 rounded-full', ghState === 'ok' ? 'bg-emerald-400' : ghState === 'bad' ? 'bg-red-400' : 'bg-sand-600')} />
              <span className="text-sand-100">
                {ghState === 'ok' ? t('github.connectedAs', { user: github?.user ?? 'GitHub' }) : ghState === 'bad' ? t('github.disconnected') : t('github.notSet')}
              </span>
            </div>
            {github?.message && <div className="text-xs text-sand-400">{github.message}</div>}
            <div className="text-xs text-sand-400">
              MCP: {github?.mcp_configured
                ? (github.mcp_running ? t('github.mcpRunning', { n: github.mcp_tools }) : `${t('github.mcpStopped')}${github.mcp_error ? ` — ${github.mcp_error}` : ''}`)
                : t('github.mcpNone')}
            </div>
            {!github?.mcp_configured && (
              <button className="btn-outline mt-1 px-2 py-1 text-xs" onClick={async () => {
                try {
                  const res = await api.mcpQuickSetup({ servers: ['github'] });
                  res.warnings.forEach((w) => toast('info', w));
                  await useStudioStore.getState().refreshMcp();
                  await refreshGithub();
                } catch (err) { toast('error', (err as Error).message); }
              }}>
                <Plug size={12} /> {t('github.addMcp')}
              </button>
            )}
          </div>
          <button className="btn-outline" disabled={!settings.github_token_set} onClick={() => useStudioStore.getState().openGithubPush(null)}>
            <Github size={14} /> {t('ghpush.title')}…
          </button>
          <p className="text-xs text-sand-500">{t('github.opsNote')}</p>
          <p className="text-xs text-sand-500">{t('github.reuseNote')}</p>
        </div>
      )}
      {tab === 'phone' && <PhoneAccessTab />}
      {tab === 'ui' && (
        <div className="space-y-4">
          <div>
            <label className="label">{t('settings.language')}</label>
            <div className="flex gap-2">
              {(['tr', 'en'] as const).map((l) => (
                <button key={l} onClick={() => set('language', l)}
                  className={clsx('btn flex-1 border', (form.language ?? lang) === l ? 'border-clay-500/60 bg-clay-500/15 text-clay-100' : 'border-white/10 text-sand-300')}>
                  {l === 'tr' ? 'Türkçe' : 'English'}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className="label"><MonitorSmartphone size={12} className="mr-1 inline" />{t('settings.layout')}</label>
            <div className="flex gap-2">
              {(['auto', 'desktop', 'mobile'] as const).map((m) => (
                <button key={m} onClick={() => setLayoutMode(m)}
                  className={clsx('btn flex-1 border', layoutMode === m ? 'border-clay-500/60 bg-clay-500/15 text-clay-100' : 'border-white/10 text-sand-300')}>
                  {t(`settings.layout_${m}`)}
                </button>
              ))}
            </div>
            <p className="mt-1 text-xs text-sand-500">{t('settings.layoutHint')}</p>
          </div>
          <div>
            <label className="label"><ShieldAlert size={12} className="mr-1 inline" />{t('settings.secretGuard')}</label>
            <select className="input" value={form.secret_guard ?? 'warn'} onChange={(e) => set('secret_guard', e.target.value as 'off' | 'warn')}>
              <option value="warn">{t('settings.secretGuardWarn')}</option>
              <option value="off">{t('settings.secretGuardOff')}</option>
            </select>
            <p className="mt-1 text-xs text-sand-500">{t('settings.secretGuardHint')}</p>
          </div>
        </div>
      )}
    </ModalShell>
  );
}

export function ProjectAndSettingsModals() {
  return (
    <>
      <ProjectModal />
      <McpModal />
      <SettingsModal />
    </>
  );
}

export default ProjectAndSettingsModals;
