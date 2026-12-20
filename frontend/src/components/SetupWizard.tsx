// FILE: frontend/src/components/SetupWizard.tsx
// İlk çalıştırma sihirbazı (API anahtarı yoksa açılır):
//   1) NVIDIA API anahtarı + bağlantı testi
//   2) Çalışma klasörü + tek tıkla MCP kurulumu (filesystem, desktop-commander, github)
//   3) Opsiyonel GitHub belirteci ve ntfy.sh bildirim konusu
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { Bell, CheckCircle2, FolderOpen, Github, KeyRound, Loader2, Plug, Rocket, XCircle } from 'lucide-react';
import { api } from '@/lib/api';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';
import { ModalShell } from '@/components/ProjectAndSettingsModals';

type McpName = 'filesystem' | 'desktop-commander' | 'github';
const MCP_CHOICES: { id: McpName; titleKey: string; descKey: string }[] = [
  { id: 'filesystem', titleKey: 'wizard.mcpFilesystem', descKey: 'wizard.mcpFilesystemDesc' },
  { id: 'desktop-commander', titleKey: 'wizard.mcpDesktop', descKey: 'wizard.mcpDesktopDesc' },
  { id: 'github', titleKey: 'wizard.mcpGithub', descKey: 'wizard.mcpGithubDesc' },
];

function StepDots({ step }: { step: number }) {
  return (
    <div className="mb-4 flex items-center justify-center gap-2">
      {[1, 2, 3].map((n) => (
        <div key={n} className="flex items-center gap-2">
          <span className={clsx('flex h-7 w-7 items-center justify-center rounded-full text-xs font-semibold',
            n < step ? 'bg-emerald-500/80 text-white' : n === step ? 'bg-clay-500 text-white' : 'bg-white/10 text-sand-400')}>{n}</span>
          {n < 3 && <span className={clsx('h-0.5 w-10 rounded', n < step ? 'bg-emerald-500/60' : 'bg-white/10')} />}
        </div>
      ))}
    </div>
  );
}

export function SetupWizard() {
  const { modal, openModal, settings, saveSettings, toast, refreshMcp, refreshGithub } = useStudioStore();
  const { t, lang, setLanguage } = useI18n();
  const open = modal === 'wizard';
  const [step, setStep] = useState(1);
  const [apiKey, setApiKey] = useState('');
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<{ ok: boolean; message: string } | null>(null);
  const [workspace, setWorkspace] = useState('');
  const [mcp, setMcp] = useState<Record<McpName, boolean>>({ filesystem: true, 'desktop-commander': false, github: false });
  const [installing, setInstalling] = useState(false);
  const [installMsg, setInstallMsg] = useState<string[]>([]);
  const [ghToken, setGhToken] = useState('');
  const [ntfy, setNtfy] = useState('');
  const [finishing, setFinishing] = useState(false);

  useEffect(() => {
    if (!open || !settings) return;
    setStep(1);
    setTest(null);
    setApiKey('');
    setWorkspace(settings.workspace_dir || '');
    setNtfy(settings.ntfy_topic || '');
    setGhToken('');
    setInstallMsg([]);
  }, [open, settings]);

  if (!open || !settings) return null;

  const close = async (markDone: boolean) => {
    if (markDone) await api.saveSettings({ setup_done: true }).catch(() => undefined);
    openModal(null);
  };

  const runTest = async () => {
    setTesting(true);
    setTest(null);
    try {
      const res = await api.testLlm({ api_key: apiKey.trim() || undefined });
      setTest(res);
      if (res.ok && apiKey.trim()) await saveSettings({ api_key: apiKey.trim() });
      return res.ok;
    } catch (err) {
      setTest({ ok: false, message: (err as Error).message });
      return false;
    } finally {
      setTesting(false);
    }
  };

  const next1 = async () => {
    if (!apiKey.trim() && !settings.api_key_set) {
      setTest({ ok: false, message: t('wizard.keyRequired') });
      return;
    }
    if (test?.ok || (await runTest())) setStep(2);
  };

  const installMcp = async () => {
    const servers = (Object.keys(mcp) as McpName[]).filter((k) => mcp[k]);
    if (!servers.length) {
      setStep(3);
      return;
    }
    if (mcp.filesystem && !workspace.trim()) {
      toast('error', t('wizard.workspaceRequired'));
      return;
    }
    setInstalling(true);
    try {
      const res = await api.mcpQuickSetup({ servers, workspace_dir: workspace.trim() || undefined });
      const lines = res.servers.map((s) => `${s.name}: ${s.status === 'running' ? `✓ ${t('wizard.running')} (${s.tools.length} ${t('wizard.tools')})` : `✗ ${s.error ?? s.status}`}`);
      setInstallMsg([...lines, ...res.warnings]);
      await refreshMcp();
      if (res.servers.every((s) => s.status === 'running')) setTimeout(() => setStep(3), 600);
    } catch (err) {
      toast('error', (err as Error).message);
    } finally {
      setInstalling(false);
    }
  };

  const finish = async () => {
    setFinishing(true);
    try {
      const update: Parameters<typeof api.saveSettings>[0] = { setup_done: true, ntfy_topic: ntfy.trim() };
      if (ghToken.trim()) update.github_token = ghToken.trim();
      if (await saveSettings(update)) {
        if (ghToken.trim()) void refreshGithub();
        toast('success', t('wizard.done'));
        openModal(null);
      }
    } finally {
      setFinishing(false);
    }
  };

  const titles = [t('wizard.step1'), t('wizard.step2'), t('wizard.step3')];
  return (
    <ModalShell title={`${t('wizard.title')} · ${titles[step - 1]}`} icon={<Rocket size={17} className="text-clay-400" />}
      onClose={() => void close(true)} wide
      footer={
        <>
          <select className="mr-auto rounded-lg bg-transparent text-xs text-sand-400 outline-none" value={lang}
            onChange={(e) => void setLanguage(e.target.value as 'tr' | 'en')} aria-label={t('settings.language')}>
            <option value="tr">Türkçe</option>
            <option value="en">English</option>
          </select>
          <button className="btn-ghost" onClick={() => void close(true)}>{t('wizard.skipAll')}</button>
          {step > 1 && <button className="btn-outline" onClick={() => setStep(step - 1)}>{t('common.back')}</button>}
          {step === 1 && (
            <button className="btn-primary" disabled={testing} onClick={() => void next1()}>
              {testing && <Loader2 size={14} className="animate-spin" />} {t('common.next')}
            </button>
          )}
          {step === 2 && (
            <>
              <button className="btn-outline" onClick={() => setStep(3)}>{t('common.skip')}</button>
              <button className="btn-primary" disabled={installing} onClick={() => void installMcp()}>
                {installing && <Loader2 size={14} className="animate-spin" />} {t('wizard.installAndContinue')}
              </button>
            </>
          )}
          {step === 3 && (
            <button className="btn-primary" disabled={finishing} onClick={() => void finish()}>
              {finishing && <Loader2 size={14} className="animate-spin" />} {t('wizard.finish')}
            </button>
          )}
        </>
      }>
      <StepDots step={step} />
      {step === 1 && (
        <div className="space-y-3">
          <p className="text-sm text-sand-300">{t('wizard.step1Info')}</p>
          <div>
            <label className="label" htmlFor="wiz-key">NVIDIA API key</label>
            <div className="relative">
              <KeyRound size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-sand-500" />
              <input id="wiz-key" className="input pl-9" type="password" autoComplete="off" value={apiKey} autoFocus
                onChange={(e) => { setApiKey(e.target.value); setTest(null); }}
                placeholder={settings.api_key_set ? `${t('settings.saved')}: ${settings.api_key_masked}` : 'nvapi-…'} />
            </div>
            <p className="mt-1 text-xs text-sand-500">
              {t('wizard.getKey')} <a className="text-clay-300 underline" href="https://build.nvidia.com" target="_blank" rel="noreferrer">build.nvidia.com</a>
            </p>
          </div>
          <button className="btn-outline" disabled={testing} onClick={() => void runTest()}>
            {testing ? <Loader2 size={14} className="animate-spin" /> : <Plug size={14} />} {t('wizard.testConnection')}
          </button>
          {test && (
            <div className={clsx('flex items-start gap-2 rounded-lg border px-3 py-2 text-sm',
              test.ok ? 'border-emerald-400/20 bg-emerald-400/10 text-emerald-100' : 'border-red-400/20 bg-red-400/10 text-red-200')}>
              {test.ok ? <CheckCircle2 size={15} className="mt-0.5 shrink-0" /> : <XCircle size={15} className="mt-0.5 shrink-0" />}
              <span>{test.message}</span>
            </div>
          )}
        </div>
      )}
      {step === 2 && (
        <div className="space-y-3">
          <p className="text-sm text-sand-300">{t('wizard.step2Info')}</p>
          <div>
            <label className="label" htmlFor="wiz-ws">{t('wizard.workspace')}</label>
            <div className="relative">
              <FolderOpen size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-sand-500" />
              <input id="wiz-ws" className="input pl-9 font-mono" value={workspace} onChange={(e) => setWorkspace(e.target.value)}
                placeholder="C:\Users\...\Projeler" />
            </div>
            <p className="mt-1 text-xs text-sand-500">{t('wizard.workspaceHint')}</p>
          </div>
          <div className="space-y-2">
            {MCP_CHOICES.map((c) => (
              <label key={c.id} className="flex cursor-pointer items-start gap-3 rounded-lg border border-white/10 p-3 hover:bg-white/[0.03]">
                <input type="checkbox" className="mt-1 h-4 w-4 accent-[#d97757]" checked={mcp[c.id]}
                  onChange={(e) => setMcp({ ...mcp, [c.id]: e.target.checked })} />
                <span>
                  <span className="block text-sm text-sand-100">{t(c.titleKey)}</span>
                  <span className="block text-xs text-sand-500">{t(c.descKey)}</span>
                </span>
              </label>
            ))}
          </div>
          <p className="text-xs text-sand-500">{t('wizard.npxNote')}</p>
          {installMsg.length > 0 && (
            <ul className="space-y-1 rounded-lg border border-white/10 bg-ink-900/60 p-3 font-mono text-xs text-sand-300">
              {installMsg.map((m, i) => <li key={i}>{m}</li>)}
            </ul>
          )}
        </div>
      )}
      {step === 3 && (
        <div className="space-y-4">
          <p className="text-sm text-sand-300">{t('wizard.step3Info')}</p>
          <div>
            <label className="label" htmlFor="wiz-gh"><Github size={12} className="mr-1 inline" />GitHub token</label>
            <input id="wiz-gh" className="input" type="password" autoComplete="off" value={ghToken} onChange={(e) => setGhToken(e.target.value)}
              placeholder={settings.github_token_set ? `${t('settings.saved')}: ${settings.github_token_masked}` : 'ghp_… / github_pat_…'} />
            <p className="mt-1 text-xs text-sand-500">{t('github.tokenHint')}</p>
          </div>
          <div>
            <label className="label" htmlFor="wiz-ntfy"><Bell size={12} className="mr-1 inline" />ntfy.sh {t('settings.ntfyTopic')}</label>
            <input id="wiz-ntfy" className="input font-mono" value={ntfy} onChange={(e) => setNtfy(e.target.value.replace(/[^A-Za-z0-9_-]/g, ''))}
              placeholder="codeagent-gizli-konu-123" maxLength={64} />
            <p className="mt-1 text-xs text-sand-500">{t('settings.ntfyHint')}</p>
          </div>
        </div>
      )}
    </ModalShell>
  );
}
