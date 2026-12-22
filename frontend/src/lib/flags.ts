/**
 * Which country flag stands for each language (the same choices Centroid makes where it has one).
 * The flag pictures are bundled in public/flags (from the MIT-licensed flag-icons set), so they load
 * offline and no outside site is asked. Windows does not draw flag emoji, so pictures are used.
 */
export const LANG_FLAG: Record<string, string> = {
  en: 'us', hi: 'in', es: 'es', fr: 'fr', de: 'de', it: 'it', pt: 'br', ar: 'sa', ur: 'in', fa: 'ir', ps: 'af', sd: 'pk',
  he: 'il', bn: 'bd', as: 'in', mr: 'in', ne: 'np', gu: 'in', pa: 'in', or: 'in', ta: 'in', te: 'in', kn: 'in', ml: 'in',
  zh: 'cn', yue: 'hk', ja: 'jp', ko: 'kr', th: 'th', my: 'mm', ru: 'ru', uk: 'ua', be: 'by', bg: 'bg', mk: 'mk', sr: 'rs',
  kk: 'kz', ky: 'kg', tg: 'tj', mn: 'mn', el: 'gr', ka: 'ge', hy: 'am', af: 'za', ast: 'es', az: 'az', bs: 'ba',
  ca: 'es-ct', ceb: 'ph', ny: 'mw', hr: 'hr', cs: 'cz', da: 'dk', nl: 'nl', et: 'ee', fil: 'ph', fi: 'fi', gl: 'es-ga',
  ha: 'ng', hu: 'hu', is: 'is', id: 'id', ga: 'ie', jv: 'id', lv: 'lv', ln: 'cd', lt: 'lt', lb: 'lu', ms: 'my', mt: 'mt',
  mi: 'nz', no: 'no', oc: 'fr', pl: 'pl', ro: 'ro', sk: 'sk', sl: 'si', so: 'so', sw: 'ke', sv: 'se', tr: 'tr', uz: 'uz',
  vi: 'vn', cy: 'gb-wls', yo: 'ng', sq: 'al', am: 'et', eu: 'es-pv', dz: 'bt', ht: 'ht', ig: 'ng', ks: 'in', km: 'kh',
  rw: 'rw', kok: 'in', ku: 'iq', ckb: 'iq', lo: 'la', la: 'va', mai: 'in', mg: 'mg', mni: 'in', om: 'et', sa: 'in',
  si: 'lk', su: 'id', tt: 'ru', bo: 'cn', ti: 'er', tk: 'tm', ug: 'cn', xh: 'za', yi: 'il', zu: 'za',
}

/** Country code for a language ('pt-BR' -> 'br', 'zh' -> 'cn'), or '' when there is no flag. */
export function flagCountry(code: string | null | undefined): string {
  const c = (code ?? '').trim().toLowerCase().replace(/_/g, '-')
  if (!c || c === 'auto') return ''
  if (LANG_FLAG[c]) return LANG_FLAG[c]
  const [base, region] = c.split('-')
  if (region && region.length === 2 && FLAG_FILES.has(region)) return region
  return LANG_FLAG[base] ?? ''
}

/** Every flag picture that ships in public/flags. */
export const FLAG_FILES = new Set(Object.values(LANG_FLAG))

export function flagUrl(country: string): string {
  return `${import.meta.env.BASE_URL}flags/${country}.svg`
}
