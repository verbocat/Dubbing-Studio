import { useSyncExternalStore } from 'react'

export type Theme = 'dark' | 'light'
const KEY = 'noun.theme'
const subs = new Set<() => void>()

function initial(): Theme {
  try {
    const s = localStorage.getItem(KEY)
    if (s === 'dark' || s === 'light') return s
  } catch {
    /* storage blocked */
  }
  return 'dark'
}
let current: Theme = initial()
if (typeof document !== 'undefined') document.documentElement.dataset.theme = current

export function setTheme(t: Theme) {
  current = t
  document.documentElement.dataset.theme = t
  try {
    localStorage.setItem(KEY, t)
  } catch {
    /* ignore */
  }
  subs.forEach((f) => f())
}
export const toggleTheme = () => setTheme(current === 'dark' ? 'light' : 'dark')
export const useTheme = () =>
  useSyncExternalStore(
    (f) => {
      subs.add(f)
      return () => void subs.delete(f)
    },
    () => current,
  )
