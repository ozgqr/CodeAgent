// FILE: frontend/src/components/SecurityModal.tsx
// Gizli bilgi koruması: gönderilecek metinde API anahtarı / belirteç / parola bulunursa Onayla / Maskele / İptal sorulur.
import { ShieldAlert } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';
import { ModalShell } from '@/components/ProjectAndSettingsModals';

export function SecurityModal() {
  const prompt = useStudioStore((s) => s.securityPrompt);
  const { t } = useI18n();
  if (!prompt) return null;
  const blocking = prompt.findings.filter((f) => f.blocking);
  const info = prompt.findings.filter((f) => !f.blocking);
  return (
    <ModalShell title={t('security.title')} icon={<ShieldAlert size={17} className="text-amber-300" />}
      onClose={() => prompt.resolve(null)}
      footer={
        <>
          <button className="btn-ghost mr-auto" onClick={() => prompt.resolve(null)}>{t('security.cancel')}</button>
          <button className="btn-outline" onClick={() => prompt.resolve('approve')}>{t('security.approve')}</button>
          <button className="btn-primary" autoFocus onClick={() => prompt.resolve('redact')}>{t('security.redact')}</button>
        </>
      }>
      <p className="text-sm text-sand-200">{t('security.body')}</p>
      <ul className="mt-3 space-y-1.5">
        {blocking.map((f, i) => (
          <li key={i} className="flex items-center gap-2 rounded-lg border border-amber-400/20 bg-amber-400/[0.07] px-3 py-1.5 text-sm">
            <span className="text-amber-200">{f.label}</span>
            <code className="ml-auto font-mono text-xs text-sand-300">{f.masked}</code>
            <span className="text-[11px] text-sand-500">{t('security.line', { n: f.line })}</span>
          </li>
        ))}
      </ul>
      {info.length > 0 && (
        <p className="mt-3 text-xs text-sand-500">{t('security.info')}: {info.map((f) => `${f.label} (${f.masked})`).join(', ')}</p>
      )}
      <p className="mt-3 text-xs text-sand-500">{t('security.hint')}</p>
    </ModalShell>
  );
}
