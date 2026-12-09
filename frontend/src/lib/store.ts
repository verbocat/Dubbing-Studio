import { useSyncExternalStore } from 'react'

/** Minimal external store. Selectors must return primitives or stable references. */
export class Store<S extends object> {
  private s: S
  private subs = new Set<() => void>()
  constructor(initial: S) {
    this.s = initial
  }
  get = () => this.s
  set = (p: Partial<S> | ((s: S) => Partial<S>)) => {
    const patch = typeof p === 'function' ? p(this.s) : p
    let changed = false
    for (const k in patch) if (!Object.is(patch[k], this.s[k])) changed = true
    if (!changed) return
    this.s = { ...this.s, ...patch }
    this.subs.forEach((f) => f())
  }
  subscribe = (f: () => void) => {
    this.subs.add(f)
    return () => void this.subs.delete(f)
  }
}

export function useSel<S extends object, T>(store: Store<S>, selector: (s: S) => T): T {
  return useSyncExternalStore(store.subscribe, () => selector(store.get()))
}

/** A single number that changes very often (the playhead). Never goes through React state. */
export class Ticker {
  value = 0
  private subs = new Set<(v: number) => void>()
  set(v: number) {
    if (v === this.value) return
    this.value = v
    this.subs.forEach((f) => f(v))
  }
  subscribe(f: (v: number) => void) {
    this.subs.add(f)
    return () => void this.subs.delete(f)
  }
}
