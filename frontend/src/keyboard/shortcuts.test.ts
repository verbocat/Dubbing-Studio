import { describe, expect, it } from 'vitest'
import { BY_ID, GROUPS, SHORTCUTS, comboFromEvent, defaultKeymap, findConflicts, formatCombo, hasMod, mayFire, normalizeCombo, type Scope } from './shortcuts'
import { PRESETS, bind, effectiveKeymap, resetAll, setPreset, setSingleKeys, getState, importKeymap, exportKeymap } from './keymap'

const SCOPES: Scope[] = ['global', 'editor', 'list', 'timeline', 'inspector', 'dialog']

describe('shortcut registry', () => {
  it('has unique ids and a description, scope and group for every action', () => {
    const ids = SHORTCUTS.map((s) => s.id)
    expect(new Set(ids).size).toBe(ids.length)
    for (const s of SHORTCUTS) {
      expect(s.description.trim().length, s.id).toBeGreaterThan(3)
      expect(SCOPES).toContain(s.scope)
      expect(GROUPS as readonly string[]).toContain(s.group)
    }
  })

  it('has no conflicting combos inside one scope (defaults)', () => {
    expect(findConflicts(defaultKeymap())).toEqual([])
  })

  it.each(Object.keys(PRESETS))('has no conflicts for the %s preset', (name) => {
    resetAll()
    setPreset(name as keyof typeof PRESETS)
    expect(findConflicts(effectiveKeymap())).toEqual([])
    resetAll()
  })

  it('detects a conflict when two actions share a combo in the same scope', () => {
    const map = { ...defaultKeymap(), 'edit.split': ['Space'] }
    expect(findConflicts(map).length).toBeGreaterThan(0)
  })

  it('has the key defaults from the spec', () => {
    const k = defaultKeymap()
    expect(k['transport.play_pause']).toEqual(['Space'])
    expect(k['app.palette']).toEqual(['Ctrl+K'])
    expect(k['app.cheatsheet']).toEqual(['?'])
    expect(BY_ID['dub.approve_next']).toBeTruthy()
  })
})

describe('combos and labels', () => {
  it('builds canonical combos from events', () => {
    expect(comboFromEvent({ key: ' ' } as KeyboardEvent)).toBe('Space')
    expect(comboFromEvent({ key: 'z', ctrlKey: true, shiftKey: true } as KeyboardEvent)).toBe('Ctrl+Shift+Z')
    expect(comboFromEvent({ key: 'k', metaKey: true } as KeyboardEvent)).toBe('Ctrl+K')
    expect(comboFromEvent({ key: 'Escape' } as KeyboardEvent)).toBe('Esc')
  })
  it('normalises combos', () => {
    expect(normalizeCombo('Shift+Ctrl+z')).toBe('Ctrl+Shift+Z')
  })
  it('renders Cmd on macOS and Ctrl elsewhere', () => {
    expect(formatCombo('Ctrl+Shift+Enter', true)).toContain('Cmd')
    expect(formatCombo('Ctrl+Shift+Enter', false)).toContain('Ctrl')
  })
})

describe('typing safety rules', () => {
  it('never fires single keys while typing', () => {
    for (const s of SHORTCUTS)
      for (const k of s.keys) if (!hasMod(k) && k !== 'Esc') expect(mayFire(s, k, true, true), `${s.id} ${k}`).toBe(false)
  })
  it('lets Esc fire while typing', () => {
    expect(mayFire(BY_ID['app.escape'], 'Esc', true, true)).toBe(true)
  })
  it('turns single-key shortcuts off when asked', () => {
    expect(mayFire(BY_ID['transport.play_pause'], 'Space', false, false)).toBe(false)
    expect(mayFire(BY_ID['app.escape'], 'Esc', false, false)).toBe(true)
  })
})

describe('keymap store', () => {
  it('refuses a conflicting rebind unless it takes the key over', () => {
    resetAll()
    const r = bind('edit.split', ['Space'])
    expect(r.ok).toBe(false)
    expect(bind('edit.split', ['Space'], true).ok).toBe(true)
    expect(findConflicts(effectiveKeymap())).toEqual([])
    resetAll()
  })
  it('round-trips export and import', () => {
    resetAll()
    setPreset('premiere')
    const text = exportKeymap()
    resetAll()
    expect(importKeymap(text).ok).toBe(true)
    expect(getState().preset).toBe('premiere')
    expect(importKeymap('not json').ok).toBe(false)
    resetAll()
  })
  it('stores the single-key setting', () => {
    setSingleKeys(false)
    expect(getState().singleKeys).toBe(false)
    setSingleKeys(true)
  })
})
