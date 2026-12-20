// FILE: frontend/src/components/mobile/MobileLayout.tsx
// Telefonlar için dokunmatik arayüz (aynı React/Vite uygulaması içinde, ayrı sunucu yok):
// yapışkan üst çubuk, soldan açılan çekmece (sohbetler, projeler, MCP, disk, ayarlar), tam ekran çıktı paneli,
// altta sabit mesaj kutusu. Masaüstü düzeni değişmez.
import { useEffect, useState, type ReactNode } from 'react';
import clsx from 'clsx';
import { Bot, Menu, MessageSquare, PanelRight, Sparkles, X } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { useI18n } from '@/i18n/useI18n';

const MOBILE_BREAKPOINT = 768;

function detectMobile(): boolean {
  if (typeof window === 'undefined') return false;
  const narrow = window.innerWidth <= MOBILE_BREAKPOINT;
  const ua = /android|iphone|ipod|blackberry|iemobile|opera mini|mobile/i.test(navigator.userAgent);
  return narrow || (ua && window.innerWidth <= 1024);
}

/** Etkin düzen: Ayarlar'daki Otomatik / Masaüstü / Mobil seçimine göre. */
export function useIsMobile(): boolean {
  const layoutMode = useStudioStore((s) => s.layoutMode);
  const [auto, setAuto] = useState(detectMobile);
  useEffect(() => {
    const onResize = () => setAuto(detectMobile());
    window.addEventListener('resize', onResize);
    window.addEventListener('orientationchange', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      window.removeEventListener('orientationchange', onResize);
    };
  }, []);
  return layoutMode === 'mobile' || (layoutMode === 'auto' && auto);
}

export function GitHubDot({ className }: { className?: string }) {
  const github = useStudioStore((s) => s.github);
  const { t } = useI18n();
  const state = !github?.token_set ? 'none' : github.connected ? 'ok' : 'bad';
  return (
    <span className={clsx('inline-block h-2 w-2 shrink-0 rounded-full', state === 'ok' ? 'bg-emerald-400' : state === 'bad' ? 'bg-red-400' : 'bg-sand-600', className)}
      title={state === 'ok' ? t('github.connectedAs', { user: github?.user ?? 'GitHub' }) : t('github.disconnected')} />
  );
}

export function MobileHeader() {
  const { mode, setMode, rightOpen, setRightOpen, setMobileNavOpen, activeChatId, chats } = useStudioStore();
  const { t } = useI18n();
  const title = chats.find((c) => c.id === activeChatId)?.title ?? 'CodeAgent';
  return (
    <header className="sticky top-0 z-30 flex items-center gap-1 border-b border-white/[0.06] bg-ink-900/90 px-1 py-1 backdrop-blur-xl"
      style={{ paddingTop: 'max(0.25rem, env(safe-area-inset-top))' }}>
      <button className="icon-btn" onClick={() => setMobileNavOpen(true)} aria-label={t('mobile.menu')}><Menu size={20} /></button>
      <Sparkles size={16} className="shrink-0 text-clay-400" />
      <div className="min-w-0 flex-1 truncate px-1 text-sm font-medium text-sand-100">{title}</div>
      <div className="flex shrink-0 rounded-lg border border-white/10 p-0.5">
        <button onClick={() => setMode('chat')} aria-label={t('mode.chat')}
          className={clsx('flex h-9 w-10 items-center justify-center rounded-md', mode === 'chat' ? 'bg-white/10 text-sand-50' : 'text-sand-400')}>
          <MessageSquare size={16} />
        </button>
        <button onClick={() => setMode('agent')} aria-label={t('mode.agent')}
          className={clsx('flex h-9 w-10 items-center justify-center rounded-md', mode === 'agent' ? 'bg-clay-500/25 text-clay-100' : 'text-sand-400')}>
          <Bot size={16} />
        </button>
      </div>
      <button className={clsx('icon-btn relative', rightOpen && 'text-clay-300')} onClick={() => setRightOpen(!rightOpen)} aria-label={t('mobile.output')}>
        <PanelRight size={19} />
        <GitHubDot className="absolute right-1.5 top-1.5" />
      </button>
    </header>
  );
}

/** Soldan açılan çekmece; içerik olarak masaüstü kenar çubuğu verilir. */
export function MobileDrawer({ children }: { children: ReactNode }) {
  const { mobileNavOpen, setMobileNavOpen } = useStudioStore();
  const { t } = useI18n();
  useEffect(() => {
    if (!mobileNavOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setMobileNavOpen(false);
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [mobileNavOpen, setMobileNavOpen]);
  return (
    <div className={clsx('fixed inset-0 z-40 transition-opacity', mobileNavOpen ? 'pointer-events-auto opacity-100' : 'pointer-events-none opacity-0')}
      aria-hidden={!mobileNavOpen}>
      <div className="absolute inset-0 bg-black/60" onClick={() => setMobileNavOpen(false)} />
      <div className={clsx('absolute inset-y-0 left-0 flex w-[86vw] max-w-sm transition-transform duration-200',
        mobileNavOpen ? 'translate-x-0' : '-translate-x-full')}>
        {children}
        <button className="icon-btn absolute right-2 top-3 bg-ink-900/80" onClick={() => setMobileNavOpen(false)} aria-label={t('common.close')}>
          <X size={18} />
        </button>
      </div>
    </div>
  );
}

/** Çıktı / artifact paneli telefonda tam ekran açılır. */
export function MobileRightSheet({ children }: { children: ReactNode }) {
  const { rightOpen, setRightOpen } = useStudioStore();
  const { t } = useI18n();
  if (!rightOpen) return null;
  return (
    <div className="fixed inset-0 z-40 flex flex-col bg-ink-950">
      <div className="flex items-center justify-end px-2 py-1" style={{ paddingTop: 'max(0.25rem, env(safe-area-inset-top))' }}>
        <button className="icon-btn" onClick={() => setRightOpen(false)} aria-label={t('common.close')}><X size={20} /></button>
      </div>
      <div className="min-h-0 flex-1 px-2 pb-2">{children}</div>
    </div>
  );
}
