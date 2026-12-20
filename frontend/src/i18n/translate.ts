// FILE: frontend/src/i18n/translate.ts
// Saf çeviri yardımcıları (React/store bağımlılığı yok). Varsayılan dil Türkçe; eksik anahtar Türkçeye, o da
// yoksa anahtarın kendisine düşer.
import tr from './tr.json';
import en from './en.json';

export type Lang = 'tr' | 'en';

type Dict = { [key: string]: string | Dict };
const DICTS: Record<Lang, Dict> = { tr: tr as Dict, en: en as Dict };

function lookup(dict: Dict, key: string): string | undefined {
  let cur: string | Dict | undefined = dict;
  for (const part of key.split('.')) {
    if (cur == null || typeof cur === 'string') return undefined;
    cur = cur[part];
  }
  return typeof cur === 'string' ? cur : undefined;
}

/** `t('a.b', {n: 3})` → çeviri; `{{n}}` yer tutucuları doldurulur. */
export function translate(lang: Lang, key: string, params?: Record<string, string | number>): string {
  const text = lookup(DICTS[lang], key) ?? lookup(DICTS.tr, key) ?? key;
  if (!params) return text;
  return text.replace(/\{\{(\w+)\}\}/g, (m, name: string) => (params[name] !== undefined ? String(params[name]) : m));
}
