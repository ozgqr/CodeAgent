// FILE: frontend/src/components/LoginGate.tsx
// LAN modu giriş ekranı: başka bir cihazdan (telefon vb.) erişimde erişim belirteci istenir.
import { useState, type FormEvent } from 'react';
import { KeyRound, Loader2, Sparkles } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';

export function LoginGate() {
  const login = useStudioStore((s) => s.login);
  const { t } = useI18n();
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!token.trim()) return;
    setBusy(true);
    setError(false);
    const ok = await login(token.trim());
    setBusy(false);
    if (!ok) setError(true);
  };

  return (
    <div className="flex h-full items-center justify-center p-4">
      <form onSubmit={submit} className="glass-strong w-full max-w-sm space-y-4 rounded-2xl p-6">
        <div className="flex items-center gap-2">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-clay-500/20 text-clay-400"><Sparkles size={18} /></div>
          <div className="font-serif text-xl text-sand-50">CodeAgent</div>
        </div>
        <p className="text-sm text-sand-300">{t('auth.info')}</p>
        <div className="relative">
          <KeyRound size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-sand-500" />
          <input className="input pl-9" type="password" autoComplete="current-password" autoFocus value={token}
            onChange={(e) => setToken(e.target.value)} placeholder={t('auth.placeholder')} aria-label={t('auth.placeholder')} />
        </div>
        {error && <div className="rounded-lg bg-red-400/10 px-3 py-2 text-sm text-red-200">{t('auth.wrong')}</div>}
        <button className="btn-primary w-full justify-center" disabled={busy || !token.trim()}>
          {busy && <Loader2 size={14} className="animate-spin" />} {t('auth.enter')}
        </button>
        <p className="text-xs text-sand-500">{t('auth.hint')}</p>
      </form>
    </div>
  );
}
