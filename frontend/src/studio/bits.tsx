import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { api } from '../lib/api'
import { useSel } from '../lib/store'
import type { DiffOp, Page, Segment, Voice } from '../lib/types'
import { useStudio } from './store'

export function usePrimary(): Segment | null {
  const ctl = useStudio()
  return useSel(ctl.store, (s) => (s.primary ? (s.segments.find((x) => x.id === s.primary) ?? null) : null))
}

/** AI only: the pipeline never waits for a person, so approval controls are hidden. */
/** The dub language code ('hi', 'es', 'ja'...), for the lang attribute of dub text so fonts and line breaks fit it. */
export function useDubLang(): string {
  const ctl = useStudio()
  return useSel(ctl.store, (s) => s.project?.dub_lang ?? '')
}

export function useAiOnly(): boolean {
  const ctl = useStudio()
  return useSel(ctl.store, (s) => s.project?.mode === 'ai_only')
}

export function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="border-b border-s3 px-3 py-3">
      <div className="mb-2 flex items-center justify-between">
        <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-faint">{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  )
}

export function WordDiff({ diff }: { diff: DiffOp[] }) {
  const dubLang = useDubLang()
  return (
    <p lang={dubLang} dir="auto" className="deva m-0 leading-relaxed">
      {diff.map((d, i) =>
        d.op === 'equal' ? (
          <span key={i}>{d.text} </span>
        ) : d.op === 'delete' ? (
          <del key={i} className="rounded bg-danger/15 px-0.5 text-danger">
            {d.text}{' '}
          </del>
        ) : (
          <ins key={i} className="rounded bg-success/15 px-0.5 text-success no-underline">
            {d.text}{' '}
          </ins>
        ),
      )}
    </p>
  )
}

let voiceCache: Voice[] | null = null
let voicePromise: Promise<Voice[]> | null = null
export function loadMyVoices(force = false): Promise<Voice[]> {
  if (force) {
    voiceCache = null
    voicePromise = null
  }
  if (voiceCache) return Promise.resolve(voiceCache)
  voicePromise ??= api
    .get<Page<Voice>>('/voices', { params: { scope: 'mine', page_size: 200 }, quiet: true })
    .then((r) => (voiceCache = r.items))
    .finally(() => (voicePromise = null))
  return voicePromise
}
export function useMyVoices() {
  const [v, setV] = useState<Voice[]>(voiceCache ?? [])
  useEffect(() => {
    let on = true
    loadMyVoices()
      .then((x) => on && setV(x))
      .catch(() => {})
    return () => {
      on = false
    }
  }, [])
  return useMemo(() => v.filter((x) => x.usable !== false), [v]) // only voices the connected service can really speak
}

export const EMOTIONS = ['neutral', 'happy', 'sad', 'angry', 'excited', 'whispers', 'laughs', 'sighs', 'curious', 'sarcastic', 'fearful', 'calm']

export const num = (v: string, d: number) => {
  const n = parseFloat(v)
  return isFinite(n) ? n : d
}
