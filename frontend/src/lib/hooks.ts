import { useCallback, useEffect, useRef, useState } from 'react'
import { api, isAbort, type RequestOpts } from './api'

export interface FetchState<T> {
  data: T | null
  error: string | null
  loading: boolean
  reload: () => void
  setData: React.Dispatch<React.SetStateAction<T | null>>
}

/** GET with abort on unmount / param change. Pass path=null to skip. */
export function useFetch<T>(path: string | null, params?: RequestOpts['params'], opts: { quiet?: boolean } = {}): FetchState<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(!!path)
  const [tick, setTick] = useState(0)
  const key = JSON.stringify(params ?? {})
  const paramsRef = useRef(params)
  paramsRef.current = params
  useEffect(() => {
    if (!path) {
      setLoading(false)
      return
    }
    const ac = new AbortController()
    setLoading(true)
    api
      .get<T>(path, { params: paramsRef.current, signal: ac.signal, quiet: opts.quiet ?? true })
      .then((d) => {
        setData(d)
        setError(null)
      })
      .catch((e) => {
        if (!isAbort(e)) setError((e as Error).message)
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false)
      })
    return () => ac.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, key, tick])
  const reload = useCallback(() => setTick((t) => t + 1), [])
  return { data, error, loading, reload, setData }
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

/** Runs an async action with a busy flag. */
export function useAction<A extends unknown[], R>(fn: (...a: A) => Promise<R>) {
  const [busy, setBusy] = useState(false)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])
  const run = useCallback(
    async (...a: A) => {
      setBusy(true)
      try {
        return await fn(...a)
      } finally {
        if (alive.current) setBusy(false)
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [fn],
  )
  return [run, busy] as const
}

export function useMedia(query: string): boolean {
  const [m, setM] = useState(() => (typeof matchMedia === 'undefined' ? false : matchMedia(query).matches))
  useEffect(() => {
    const mq = matchMedia(query)
    const h = () => setM(mq.matches)
    mq.addEventListener('change', h)
    h()
    return () => mq.removeEventListener('change', h)
  }, [query])
  return m
}
