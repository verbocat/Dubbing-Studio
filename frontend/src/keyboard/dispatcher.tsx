import { useEffect, useRef } from 'react'
import { keyIndex, getState } from './keymap'
import { BY_ID, comboFromEvent, isTypingTarget, mayFire, type Scope } from './shortcuts'

type Handler = (e: KeyboardEvent) => unknown

/** Stack of handler maps. The most recently registered handler for an action wins. */
const stack: { owner: symbol; handlers: Record<string, Handler> }[] = []
const activeScopes = new Set<Scope>()
const lastFire = new Map<string, number>()
export const FRAME_MS = 16

export function registerHandlers(handlers: Record<string, Handler>): () => void {
  const entry = { owner: Symbol('h'), handlers }
  stack.push(entry)
  return () => {
    const i = stack.indexOf(entry)
    if (i >= 0) stack.splice(i, 1)
  }
}
export function setScopeActive(scope: Scope, on: boolean) {
  if (on) activeScopes.add(scope)
  else activeScopes.delete(scope)
}
const findHandler = (id: string): Handler | undefined => {
  for (let i = stack.length - 1; i >= 0; i--) if (stack[i].handlers[id]) return stack[i].handlers[id]
  return undefined
}

/** Region scope of the focused element: nearest ancestor with data-scope. */
function regionScope(t: EventTarget | null): Scope | null {
  const el = (t as HTMLElement | null)?.closest?.('[data-scope]') as HTMLElement | null
  const s = el?.dataset.scope as Scope | undefined
  return s && s !== 'dialog' ? s : null
}

function isActivatable(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el?.tagName) return false
  if (['BUTTON', 'A', 'SUMMARY'].includes(el.tagName)) return true
  const r = el.getAttribute('role')
  return r === 'button' || r === 'tab' || r === 'checkbox' || r === 'switch' || r === 'menuitem'
}

/** Pure resolver, exported for tests: which action would this key event trigger? */
export function resolveAction(e: KeyboardEvent, opts: { dialogOpen?: boolean; scopes?: Scope[] } = {}): string | null {
  const combo = comboFromEvent(e)
  if (!combo) return null
  const idx = keyIndex()
  // Space / Enter on a focused button, link or tab must keep activating it
  if ((combo === 'Space' || combo === 'Enter') && isActivatable(e.target)) return null
  const typing = isTypingTarget(e.target)
  const singleKeys = getState().singleKeys
  const region = regionScope(e.target)
  const order: Scope[] = opts.dialogOpen
    ? ['dialog']
    : [...(region ? [region] : []), ...(opts.scopes ?? [...activeScopes]).filter((s) => s !== region), 'global']
  for (const sc of order) {
    const id = idx.get(sc)?.get(combo)
    if (!id) continue
    if (!mayFire(BY_ID[id], combo, typing, singleKeys)) continue
    return id
  }
  return null
}

function onKeyDown(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing) return
  const dialogOpen = !!document.querySelector('[data-scope="dialog"]')
  const id = resolveAction(e, { dialogOpen })
  if (!id) return
  const def = BY_ID[id]
  const h = findHandler(id)
  if (!h) return
  if (e.repeat) {
    if (!def.repeat) {
      e.preventDefault()
      return
    }
    const now = performance.now()
    if (now - (lastFire.get(id) ?? 0) < FRAME_MS) {
      e.preventDefault()
      return
    }
    lastFire.set(id, now)
  }
  const r = h(e)
  if (r !== false) e.preventDefault()
}

export const hasHandler = (id: string) => !!findHandler(id)
/** Run an action from the command palette or a button (no keyboard event involved). */
export function runAction(id: string): boolean {
  const h = findHandler(id)
  if (!h) return false
  h(new KeyboardEvent('keydown'))
  return true
}

let attached = 0
function attach() {
  if (attached++ === 0) window.addEventListener('keydown', onKeyDown)
}
function detach() {
  if (--attached === 0) window.removeEventListener('keydown', onKeyDown)
}

/** Mount once at the app root. */
export function ShortcutHost() {
  useEffect(() => {
    attach()
    return detach
  }, [])
  return null
}

/**
 * Register action handlers for as long as the component is mounted.
 * Handlers are read through a ref so they can close over fresh state without re-registering.
 */
export function useShortcutHandlers(handlers: Record<string, Handler>, scope?: Scope) {
  const ref = useRef(handlers)
  ref.current = handlers
  useEffect(() => {
    const proxy: Record<string, Handler> = {}
    for (const id of Object.keys(ref.current)) proxy[id] = (e) => ref.current[id]?.(e)
    const off = registerHandlers(proxy)
    if (scope) setScopeActive(scope, true)
    return () => {
      off()
      if (scope) setScopeActive(scope, false)
    }
    // the set of action ids is assumed stable for the life of the component
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
}
