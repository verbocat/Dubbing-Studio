import { useSyncExternalStore } from 'react'
import { api } from '../lib/api'
import { BY_ID, SHORTCUTS, defaultKeymap, findConflicts, normalizeCombo, type KeyMap, type Scope } from './shortcuts'

export type PresetName = 'default' | 'audacity' | 'filmora' | 'premiere'

/** Presets only override the actions whose keys differ between editors. */
export const PRESETS: Record<PresetName, { label: string; overrides: KeyMap }> = {
  default: { label: 'Noun default', overrides: {} },
  audacity: {
    label: 'Audacity-style',
    overrides: {
      'edit.split': ['Ctrl+I'],
      'marks.add_marker': ['Ctrl+Alt+M'],
      'marks.next_marker': ['Ctrl+Alt+Shift+M'],
      'view.zoom_in': ['Ctrl+=', '='],
      'view.zoom_fit': ['Ctrl+0', '\\'],
      'edit.trim_start': ['Alt+['],
      'edit.trim_end': ['Alt+]'],
      'view.follow': ['Shift+F'],
    },
  },
  filmora: {
    label: 'Filmora-style',
    overrides: {
      'edit.split': ['Ctrl+B'],
      'edit.delete': ['Delete', 'Backspace'],
      'view.snap': ['Shift+S'],
      'view.zoom_fit': ['Shift+Z'],
      'view.zoom_selection': ['Alt+Z'],
    },
  },
  premiere: {
    label: 'Premiere / Resolve-style',
    overrides: {
      'edit.split': ['Ctrl+\\'],
      'edit.trim_start': ['Q'],
      'edit.trim_end': ['W'],
      'app.palette': ['Ctrl+Shift+P'],
      'view.zoom_fit': ['Shift+Z', '\\'],
      'view.zoom_selection': ['Alt+Z'],
      'marks.next_marker': ['Shift+M'],
    },
  },
}

export interface KeymapState {
  preset: PresetName
  overrides: KeyMap
  /** single-key shortcuts (no Ctrl/Alt) can be turned off for screen-reader users */
  singleKeys: boolean
}

const LS = 'noun.keymap'
let state: KeymapState = load()
const subs = new Set<() => void>()
let cacheKey = ''
let cacheMap: KeyMap = defaultKeymap()

function load(): KeymapState {
  try {
    const raw = JSON.parse(localStorage.getItem(LS) || 'null')
    if (raw && typeof raw === 'object') return sanitizeState(raw)
  } catch {
    /* ignore corrupt storage */
  }
  return { preset: 'default', overrides: {}, singleKeys: true }
}

export function sanitizeState(raw: any): KeymapState {
  const overrides: KeyMap = {}
  if (raw?.overrides && typeof raw.overrides === 'object') {
    for (const [id, keys] of Object.entries(raw.overrides)) {
      if (BY_ID[id] && Array.isArray(keys)) overrides[id] = keys.filter((k) => typeof k === 'string' && k).map(normalizeCombo)
    }
  }
  const preset = (raw?.preset in PRESETS ? raw.preset : 'default') as PresetName
  return { preset, overrides, singleKeys: raw?.singleKeys !== false }
}

export function effectiveKeymap(s: KeymapState = state): KeyMap {
  const k = JSON.stringify(s)
  if (k === cacheKey) return cacheMap
  cacheKey = k
  cacheMap = { ...defaultKeymap(), ...PRESETS[s.preset].overrides, ...s.overrides }
  return cacheMap
}

export const getState = () => state
export const keysFor = (id: string) => effectiveKeymap()[id] ?? []

function commit(next: KeymapState, push = true) {
  state = next
  try {
    localStorage.setItem(LS, JSON.stringify(state))
  } catch {
    /* ignore */
  }
  subs.forEach((f) => f())
  if (push) schedulePush()
}

let pushTimer: ReturnType<typeof setTimeout> | undefined
function schedulePush() {
  clearTimeout(pushTimer)
  pushTimer = setTimeout(() => {
    api.put('/auth/keymap', state, { quiet: true }).catch(() => {
      /* offline or signed out: the local copy stays authoritative */
    })
  }, 600)
}

/** After sign-in: prefer the server copy; fall back to what is stored locally. */
export async function syncKeymapFromServer(signal?: AbortSignal) {
  try {
    const r = await api.get<{ keymap: any }>('/auth/keymap', { signal, quiet: true })
    if (r.keymap && (r.keymap.overrides || r.keymap.preset)) commit(sanitizeState(r.keymap), false)
  } catch {
    /* keep the local copy */
  }
}

export function setPreset(p: PresetName) {
  commit({ ...state, preset: p, overrides: {} })
}
export function setSingleKeys(v: boolean) {
  commit({ ...state, singleKeys: v })
}
export function resetAll() {
  commit({ preset: 'default', overrides: {}, singleKeys: state.singleKeys })
}
export function resetAction(id: string) {
  const o = { ...state.overrides }
  delete o[id]
  commit({ ...state, overrides: o })
}

export interface BindResult {
  ok: boolean
  conflictWith?: string[]
}
/** Replace an action's keys. Conflicts inside the same scope are refused unless `steal` is set. */
export function bind(id: string, keys: string[], steal = false): BindResult {
  const def = BY_ID[id]
  const norm = keys.map(normalizeCombo)
  const cur = { ...effectiveKeymap() }
  const clash: string[] = []
  for (const o of SHORTCUTS) {
    if (o.id === id || o.scope !== def.scope) continue
    if ((cur[o.id] ?? []).some((c) => norm.includes(c))) clash.push(o.id)
  }
  if (clash.length && !steal) return { ok: false, conflictWith: clash }
  const overrides = { ...state.overrides, [id]: norm }
  for (const o of clash) overrides[o] = (cur[o] ?? []).filter((c) => !norm.includes(c))
  commit({ ...state, overrides })
  return { ok: true }
}

export function exportKeymap(): string {
  return JSON.stringify({ app: 'noun-dubbing-keymap', version: 1, ...state, effective: effectiveKeymap() }, null, 2)
}
export function importKeymap(text: string): { ok: boolean; message: string } {
  try {
    const raw = JSON.parse(text)
    const s = sanitizeState(raw)
    const merged = effectiveKeymap(s)
    const conflicts = findConflicts(merged)
    if (conflicts.length) return { ok: false, message: `That keymap has ${conflicts.length} conflicting key(s), for example ${conflicts[0].combo}.` }
    commit(s)
    return { ok: true, message: 'Keymap imported.' }
  } catch {
    return { ok: false, message: 'That file is not a valid keymap.' }
  }
}

export function useKeymap() {
  return useSyncExternalStore(
    (f) => {
      subs.add(f)
      return () => void subs.delete(f)
    },
    () => state,
  )
}

/** Lookup index scope -> combo -> action id, rebuilt only when the keymap changes. */
let idx = new Map<Scope, Map<string, string>>()
export function keyIndex(): Map<Scope, Map<string, string>> {
  const m = effectiveKeymap()
  if (m !== (idx as any).__src) {
    const next = new Map<Scope, Map<string, string>>()
    for (const def of SHORTCUTS) {
      const sm = next.get(def.scope) ?? new Map<string, string>()
      for (const c of m[def.id] ?? []) sm.set(normalizeCombo(c), def.id)
      next.set(def.scope, sm)
    }
    ;(next as any).__src = m
    idx = next
  }
  return idx
}
