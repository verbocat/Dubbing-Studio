import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useStudio } from './store'
import { useEngine } from './ctx'

/** Subscribe to playhead changes without re-rendering React. The callback runs on every tick. */
export function usePlayhead(fn: (t: number) => void) {
  const ctl = useStudio()
  const ref = useRef(fn)
  ref.current = fn
  useEffect(() => {
    ref.current(ctl.playhead.value)
    return ctl.playhead.subscribe((t) => ref.current(t))
  }, [ctl])
}

export function useIsPlaying(): boolean {
  const engine = useEngine()
  return useSyncExternalStore(
    (f) => engine.onPlayState(f),
    () => engine.isPlaying,
  )
}

/** Plain text element updated imperatively at playhead rate (no React renders). */
export function useClockRef<T extends HTMLElement>(format: (t: number) => string) {
  const el = useRef<T>(null)
  usePlayhead((t) => {
    if (el.current) el.current.textContent = format(t)
  })
  return el
}

export function useDebouncedValue<T>(v: T, ms: number): T {
  const [d, setD] = useState(v)
  useEffect(() => {
    const t = setTimeout(() => setD(v), ms)
    return () => clearTimeout(t)
  }, [v, ms])
  return d
}
