import { useEffect, useRef } from 'react'
import { api } from './api'

export interface ProjectEvent {
  id: number
  type: string
  data: Record<string, any>
}

const TYPES = ['progress', 'step', 'job', 'paused', 'error']

/**
 * Live project events over SSE, falling back to polling /events/poll when the stream is unavailable.
 * Closes the stream and clears timers on unmount.
 */
export function useProjectEvents(projectId: string | undefined, onEvent: (e: ProjectEvent) => void, enabled = true) {
  const cb = useRef(onEvent)
  cb.current = onEvent
  useEffect(() => {
    if (!projectId || !enabled) return
    let es: EventSource | null = null
    let pollTimer: ReturnType<typeof setTimeout> | undefined
    let last = 0
    let stopped = false
    const ac = new AbortController()

    const poll = async () => {
      if (stopped) return
      try {
        const r = await api.get<{ events: ProjectEvent[] }>(`/projects/${projectId}/events/poll`, { params: { after: last }, signal: ac.signal, quiet: true })
        for (const e of r.events) {
          last = Math.max(last, e.id)
          cb.current(e)
        }
      } catch {
        /* retry on the next tick */
      }
      if (!stopped) pollTimer = setTimeout(poll, 2500)
    }

    const connect = () => {
      if (typeof EventSource === 'undefined') return void poll()
      es = new EventSource(`/api/dub/v2/projects/${projectId}/events`, { withCredentials: true })
      let failures = 0
      es.onopen = () => (failures = 0)
      for (const t of TYPES) {
        es.addEventListener(t, (ev) => {
          const m = ev as MessageEvent
          const id = Number(m.lastEventId) || 0
          last = Math.max(last, id)
          let data: Record<string, any> = {}
          try {
            data = JSON.parse(m.data)
          } catch {
            /* ignore malformed frame */
          }
          cb.current({ id, type: t, data })
        })
      }
      es.onerror = () => {
        failures++
        if (failures >= 3 && !stopped) {
          es?.close()
          es = null
          void poll()
        }
      }
    }
    connect()
    return () => {
      stopped = true
      ac.abort()
      es?.close()
      clearTimeout(pollTimer)
    }
  }, [projectId, enabled])
}
