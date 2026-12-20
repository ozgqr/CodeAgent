// FILE: frontend/src/i18n/useI18n.ts
// Bileşenler için çeviri kancası: dil, Zustand store'unda tutulur (localStorage + backend ayarı ile kalıcı).
import { useCallback } from 'react';
import { useStudioStore } from '@/store/useStudioStore';
import { translate, type Lang } from './translate';

export function useI18n(): { lang: Lang; t: (key: string, params?: Record<string, string | number>) => string; setLanguage: (l: Lang) => Promise<void> } {
  const lang = useStudioStore((s) => s.language);
  const setLanguage = useStudioStore((s) => s.setLanguage);
  const t = useCallback((key: string, params?: Record<string, string | number>) => translate(lang, key, params), [lang]);
  return { lang, t, setLanguage };
}
