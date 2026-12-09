/**
 * Central shortcut registry (section 9A). Every action: id, default keys, scope, description.
 * Combos are written in one canonical form: modifiers in the order Ctrl, Alt, Shift, then the key.
 * "Ctrl" means Ctrl on Windows/Linux and Cmd on macOS.
 */
export type Scope = 'global' | 'editor' | 'list' | 'timeline' | 'inspector' | 'dialog'

export interface ShortcutDef {
  id: string
  group: string
  description: string
  keys: string[]
  scope: Scope
  /** key repeats while held (throttled to the frame rate) */
  repeat?: boolean
  /** the combo is also a native text-editing command: never hijack it inside a text field */
  native?: boolean
}

const d = (group: string, id: string, description: string, keys: string[], scope: Scope = 'editor', extra: Partial<ShortcutDef> = {}): ShortcutDef => ({
  id,
  group,
  description,
  keys,
  scope,
  ...extra,
})

export const GROUPS = ['Transport', 'Selection and edit', 'Marks', 'View', 'Tracks', 'Dubbing actions', 'App'] as const

export const SHORTCUTS: ShortcutDef[] = [
  // Transport
  d('Transport', 'transport.play_pause', 'Play / pause', ['Space']),
  d('Transport', 'transport.loop_segment', 'Loop-play the selected segment', ['Shift+Space']),
  d('Transport', 'transport.shuttle_back', 'Shuttle backward (repeat to speed up)', ['J']),
  d('Transport', 'transport.shuttle_pause', 'Shuttle pause', ['K']),
  d('Transport', 'transport.shuttle_forward', 'Shuttle forward (repeat to speed up)', ['L']),
  d('Transport', 'transport.step_back', 'Step 1 frame back', ['Left'], 'editor', { repeat: true }),
  d('Transport', 'transport.step_forward', 'Step 1 frame forward', ['Right'], 'editor', { repeat: true }),
  d('Transport', 'transport.jump_back', 'Jump 1 second back', ['Shift+Left'], 'editor', { repeat: true }),
  d('Transport', 'transport.jump_forward', 'Jump 1 second forward', ['Shift+Right'], 'editor', { repeat: true }),
  d('Transport', 'transport.go_start', 'Go to project start', ['Home']),
  d('Transport', 'transport.go_end', 'Go to project end', ['End']),
  d('Transport', 'transport.prev_boundary', 'Previous segment boundary', ['Up'], 'editor', { repeat: true }),
  d('Transport', 'transport.next_boundary', 'Next segment boundary', ['Down'], 'editor', { repeat: true }),
  d('Transport', 'transport.prev_word', 'Previous word boundary', ['Ctrl+Left'], 'editor', { repeat: true, native: true }),
  d('Transport', 'transport.next_word', 'Next word boundary', ['Ctrl+Right'], 'editor', { repeat: true, native: true }),

  // Selection and edit
  d('Selection and edit', 'list.prev', 'Select previous segment', ['Up'], 'list', { repeat: true }),
  d('Selection and edit', 'list.next', 'Select next segment', ['Down'], 'list', { repeat: true }),
  d('Selection and edit', 'list.extend_prev', 'Extend selection up', ['Shift+Up'], 'list', { repeat: true }),
  d('Selection and edit', 'list.extend_next', 'Extend selection down', ['Shift+Down'], 'list', { repeat: true }),
  d('Selection and edit', 'edit.select_all', 'Select all segments', ['Ctrl+A'], 'list', { native: true }),
  d('Selection and edit', 'edit.split', 'Split at playhead', ['S', 'Ctrl+B', 'Ctrl+I']),
  d('Selection and edit', 'edit.delete', 'Delete selected (ripple off)', ['Delete', 'Backspace']),
  d('Selection and edit', 'edit.duplicate', 'Duplicate', ['Ctrl+D']),
  d('Selection and edit', 'edit.copy', 'Copy segments', ['Ctrl+C'], 'list', { native: true }),
  d('Selection and edit', 'edit.cut', 'Cut segments', ['Ctrl+X'], 'list', { native: true }),
  d('Selection and edit', 'edit.paste', 'Paste segments', ['Ctrl+V'], 'list', { native: true }),
  d('Selection and edit', 'edit.undo', 'Undo', ['Ctrl+Z'], 'editor', { native: true }),
  d('Selection and edit', 'edit.redo', 'Redo', ['Ctrl+Shift+Z', 'Ctrl+Y'], 'editor', { native: true }),
  d('Selection and edit', 'edit.nudge_left', 'Nudge clip 10 ms earlier', ['Alt+Left'], 'editor', { repeat: true }),
  d('Selection and edit', 'edit.nudge_right', 'Nudge clip 10 ms later', ['Alt+Right'], 'editor', { repeat: true }),
  d('Selection and edit', 'edit.nudge_left_100', 'Nudge clip 100 ms earlier', ['Alt+Shift+Left'], 'editor', { repeat: true }),
  d('Selection and edit', 'edit.nudge_right_100', 'Nudge clip 100 ms later', ['Alt+Shift+Right'], 'editor', { repeat: true }),
  d('Selection and edit', 'edit.nudge_left_frame', 'Nudge clip 1 frame earlier', ['Ctrl+Alt+Left'], 'editor', { repeat: true }),
  d('Selection and edit', 'edit.nudge_right_frame', 'Nudge clip 1 frame later', ['Ctrl+Alt+Right'], 'editor', { repeat: true }),
  d('Selection and edit', 'edit.trim_start', 'Trim clip start to playhead', ['[']),
  d('Selection and edit', 'edit.trim_end', 'Trim clip end to playhead', [']']),
  d('Selection and edit', 'edit.merge', 'Merge with next segment', ['Ctrl+M']),

  // Marks
  d('Marks', 'marks.set_in', 'Set in point on the selection', ['I']),
  d('Marks', 'marks.set_out', 'Set out point on the selection', ['O']),
  d('Marks', 'marks.add_marker', 'Add marker or comment at playhead', ['M']),
  d('Marks', 'marks.next_marker', 'Go to next marker', ['Shift+M']),

  // View
  d('View', 'view.zoom_in', 'Zoom in', ['Ctrl+=', '='], 'editor', { repeat: true }),
  d('View', 'view.zoom_out', 'Zoom out', ['Ctrl+-', '-'], 'editor', { repeat: true }),
  d('View', 'view.zoom_fit', 'Zoom to fit project', ['Ctrl+0', '\\']),
  d('View', 'view.zoom_selection', 'Zoom to selection', ['Z']),
  d('View', 'view.snap', 'Toggle snapping', ['N']),
  d('View', 'view.follow', 'Follow playhead (auto-scroll) on or off', ['F']),
  d('View', 'view.monitor_original', 'Monitor: original audio', ['1']),
  d('View', 'view.monitor_dub', 'Monitor: dub only', ['2']),
  d('View', 'view.monitor_mix', 'Monitor: final mix', ['3']),

  // Tracks
  d('Tracks', 'tracks.mute', 'Mute lane of the selection', ['Alt+M'], 'timeline'),
  d('Tracks', 'tracks.solo', 'Solo lane of the selection', ['Alt+S'], 'timeline'),

  // Dubbing actions
  d('Dubbing actions', 'dub.edit_text', 'Edit text of the selected segment (Script tab)', ['Enter']),
  d('Dubbing actions', 'dub.save_regen', "Save and regenerate this segment's voice", ['Ctrl+Enter']),
  d('Dubbing actions', 'dub.approve_next', 'Approve the segment and go to the next', ['Ctrl+Shift+Enter']),
  d('Dubbing actions', 'dub.request_changes', 'Request changes (opens the comment box)', ['Ctrl+Shift+R']),
  d('Dubbing actions', 'dub.prev_review', 'Previous segment needing review', ['Alt+Up']),
  d('Dubbing actions', 'dub.next_review', 'Next segment needing review', ['Alt+Down']),
  d('Dubbing actions', 'dub.delivery_tab', 'Open the Delivery tab and focus the tag picker', ['Ctrl+E']),
  d('Dubbing actions', 'dub.paste_target', 'Paste clipboard as the new target line (diff first)', ['Ctrl+Shift+V'], 'editor', { native: true }),
  d('Dubbing actions', 'dub.ab_take', 'A/B play current and previous take', ['Alt+T']),
  d('Dubbing actions', 'dub.add_overlap', "Add an overlapping line on another speaker's lane", ['Ctrl+Shift+O']),
  d('Dubbing actions', 'dub.lock', 'Lock or unlock the segment', ['Ctrl+L']),
  d('Dubbing actions', 'dub.run_qc', 'Run QC on the selection', ['Ctrl+Shift+Q']),

  // App
  d('App', 'app.save', 'Save now (autosave stays on)', ['Ctrl+S']),
  d('App', 'app.find', 'Find', ['Ctrl+F']),
  d('App', 'app.replace', 'Find and replace', ['Ctrl+H']),
  d('App', 'app.palette', 'Command palette (search every action)', ['Ctrl+K'], 'global'),
  d('App', 'app.cheatsheet', 'Shortcut cheat sheet', ['?'], 'global'),
  d('App', 'app.escape', 'Clear selection', ['Esc']),
  d('App', 'dialog.close', 'Close dialog', ['Esc'], 'dialog'),
]

export const BY_ID: Record<string, ShortcutDef> = Object.fromEntries(SHORTCUTS.map((s) => [s.id, s]))
export type KeyMap = Record<string, string[]>

export function defaultKeymap(): KeyMap {
  return Object.fromEntries(SHORTCUTS.map((s) => [s.id, [...s.keys]]))
}

/* ---------------- combos ---------------- */
const NAMED: Record<string, string> = {
  ' ': 'Space',
  ArrowLeft: 'Left',
  ArrowRight: 'Right',
  ArrowUp: 'Up',
  ArrowDown: 'Down',
  Escape: 'Esc',
  Del: 'Delete',
}

export interface KeyLike {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  altKey?: boolean
  shiftKey?: boolean
}

/** Turn a keyboard event into the canonical combo string, or '' for a bare modifier press. */
export function comboFromEvent(e: KeyLike): string {
  let k = e.key
  if (['Control', 'Shift', 'Alt', 'Meta', 'AltGraph', 'Dead', 'Unidentified', 'CapsLock'].includes(k)) return ''
  k = NAMED[k] ?? k
  const isChar = k.length === 1
  const isLetter = isChar && /[a-z]/i.test(k)
  if (isLetter) k = k.toUpperCase()
  const parts: string[] = []
  if (e.ctrlKey || e.metaKey) parts.push('Ctrl')
  if (e.altKey) parts.push('Alt')
  // Shift is implied by punctuation such as "?" or "+", so only keep it for letters and named keys
  if (e.shiftKey && (isLetter || !isChar || /[0-9]/.test(k))) parts.push('Shift')
  // Shift+= arrives as "+": treat it as zoom-in's "=" family only when the user remaps it
  parts.push(k)
  return parts.join('+')
}

export const hasMod = (combo: string) => /^(Ctrl|Alt)\+/.test(combo)
export const hasCtrl = (combo: string) => combo.startsWith('Ctrl+')

export function normalizeCombo(c: string): string {
  const parts = c.split('+').filter(Boolean)
  const key = c.endsWith('++') ? '+' : parts[parts.length - 1]
  const mods = new Set(parts.slice(0, -1).map((m) => (m === 'Cmd' || m === 'Meta' || m === 'Control' ? 'Ctrl' : m)))
  const out = ['Ctrl', 'Alt', 'Shift'].filter((m) => mods.has(m))
  return [...out, key.length === 1 ? key.toUpperCase() : key].join('+')
}

/* ---------------- labels ---------------- */
export const isMac = () => typeof navigator !== 'undefined' && /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent || '')

const SYMBOL: Record<string, string> = { Left: '←', Right: '→', Up: '↑', Down: '↓' }

export function formatCombo(combo: string, mac: boolean = isMac()): string {
  return combo
    .split('+')
    .map((p, i, a) => {
      if (p === '' && i === a.length - 1) return '+'
      if (p === 'Ctrl') return mac ? 'Cmd' : 'Ctrl'
      if (p === 'Alt') return mac ? 'Option' : 'Alt'
      return SYMBOL[p] ?? p
    })
    .filter((p, i, a) => !(p === '' && a[i + 1] === ''))
    .join('+')
}
export const formatKeys = (keys: string[], mac?: boolean) => keys.map((k) => formatCombo(k, mac)).join(' / ')

/* ---------------- conflicts ---------------- */
export interface Conflict {
  scope: Scope
  combo: string
  ids: string[]
}

/** A combo may appear only once per scope. Returns every violation. */
export function findConflicts(map: KeyMap): Conflict[] {
  const seen = new Map<string, string[]>()
  for (const def of SHORTCUTS) {
    for (const k of map[def.id] ?? []) {
      const key = `${def.scope}|${normalizeCombo(k)}`
      seen.set(key, [...(seen.get(key) ?? []), def.id])
    }
  }
  const out: Conflict[] = []
  for (const [key, ids] of seen) {
    if (new Set(ids).size > 1) {
      const [scope, combo] = [key.slice(0, key.indexOf('|')) as Scope, key.slice(key.indexOf('|') + 1)]
      out.push({ scope, combo, ids })
    }
  }
  return out
}

/* ---------------- typing safety ---------------- */
export function isTypingTarget(el: EventTarget | null): boolean {
  const n = el as HTMLElement | null
  if (!n || !n.tagName) return false
  const tag = n.tagName
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (tag === 'INPUT') {
    const t = (n as HTMLInputElement).type
    return !['checkbox', 'radio', 'button', 'submit', 'reset', 'range', 'file', 'color', 'image'].includes(t)
  }
  if (n.isContentEditable) return true
  const role = n.getAttribute?.('role')
  if (role === 'textbox' || role === 'combobox' || role === 'searchbox') return true
  return !!n.closest?.('[data-tagbox]')
}

/**
 * Whether a combo may fire. While typing only Ctrl/Cmd combos and Esc may fire, and never the ones
 * that are native text-editing commands. With single-key shortcuts off, only modified combos fire.
 */
export function mayFire(def: ShortcutDef, combo: string, typing: boolean, singleKeys: boolean): boolean {
  if (typing) {
    if (combo === 'Esc') return true
    if (!hasCtrl(combo)) return false
    if (def.native) return false
  }
  if (!singleKeys && !hasMod(combo) && combo !== 'Esc') return false
  return true
}
