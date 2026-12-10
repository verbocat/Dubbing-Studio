import { useEffect, useRef, useState } from 'react'
import { RotateCcw } from 'lucide-react'
import { useSel } from '../lib/store'
import type { Segment } from '../lib/types'
import { Button, Field } from '../components/ui'
import { confirm, toast } from '../state/ui'
import { useStudio } from './store'
import { useEngine } from './ctx'

type Key = 'gain' | 'pitch' | 'bass' | 'treble' | 'tempo'
type Draft = Partial<Record<Key, number>>
const FX_KEYS = ['pitch', 'bass', 'treble', 'tempo'] as const

const lines = (n: number) => `${n} line${n === 1 ? '' : 's'}`
const sign = (v: number) => (v > 0 ? '+' : '')
const SLIDERS: { k: Key; label: string; min: number; max: number; step: number; neutral: number; fmt: (v: number) => string; hint: string }[] = [
  { k: 'gain', label: 'Volume', min: -24, max: 12, step: 0.5, neutral: 0, fmt: (v) => `${sign(v)}${v.toFixed(1)} dB`, hint: 'Louder or quieter.' },
  { k: 'pitch', label: 'Pitch', min: -6, max: 6, step: 0.5, neutral: 0, fmt: (v) => `${sign(v)}${v.toFixed(1)} semitones`, hint: 'Higher and younger, or deeper and older.' },
  { k: 'bass', label: 'Warmth (bass)', min: -12, max: 12, step: 1, neutral: 0, fmt: (v) => `${sign(v)}${v} dB`, hint: 'More body, or thinner.' },
  { k: 'treble', label: 'Brightness (treble)', min: -12, max: 12, step: 1, neutral: 0, fmt: (v) => `${sign(v)}${v} dB`, hint: 'Clearer and sharper, or softer.' },
  { k: 'tempo', label: 'Speed', min: 0.7, max: 1.5, step: 0.01, neutral: 1, fmt: (v) => `${v.toFixed(2)}x`, hint: 'Faster or slower, with the same pitch.' },
]

/** Changes to one line that are heard at once and need no new voice. */
export function InstantTweaks({ seg }: { seg: Segment }) {
  const ctl = useStudio()
  const engine = useEngine()
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  const fx = seg.fx ?? {}
  const value = (k: Key) => (k === 'gain' ? seg.gain_db : (fx[k] ?? 1 * (k === 'tempo' ? 1 : 0)))
  const hear = () => {
    clearTimeout(timer.current)
    timer.current = setTimeout(() => void engine.previewSegment(seg.id), 250)
  }
  const set = (k: Key, v: number) => {
    if (k === 'gain') {
      ctl.queuePatch(seg.id, { gain_db: v })
      engine.liveGain(seg.id, v)
    } else ctl.queuePatch(seg.id, { fx: { ...fx, [k]: v } })
    hear()
  }
  const changed = seg.gain_db !== 0 || FX_KEYS.some((k) => fx[k] !== undefined && fx[k] !== (k === 'tempo' ? 1 : 0))
  const tempo = fx.tempo ?? 1
  const len = (seg.fit?.measured_ms ?? 0) / tempo
  const slot = seg.fit?.slot_ms ?? 0
  const noAudio = !seg.has_audio
  return (
    <div className="mb-3 rounded-lg border border-s3 bg-s2/40 p-2.5" data-testid="instant-tweaks">
      <div className="mb-1 flex items-center justify-between">
        <strong className="text-sm">Instant tweaks</strong>
        <Button
          size="sm"
          disabled={!changed || noAudio}
          onClick={() => {
            ctl.queuePatch(seg.id, { fx: {}, gain_db: 0 })
            engine.liveGain(seg.id, 0)
            hear()
          }}
        >
          <RotateCcw size={12} /> Reset
        </Button>
      </div>
      <p className="m-0 mb-2 text-xs text-faint">{noAudio ? 'Generate this line first (Regenerate), then tweak it here.' : 'Heard right away. No Regenerate, no cost. Applies to the export too.'}</p>
      {SLIDERS.map((s) => (
        <Field key={s.k} label={`${s.label} ${s.fmt(value(s.k))}`} htmlFor={`fx-${s.k}`} hint={s.hint}>
          <input
            id={`fx-${s.k}`}
            type="range"
            className="w-full"
            min={s.min}
            max={s.max}
            step={s.step}
            disabled={noAudio}
            value={value(s.k)}
            onChange={(e) => set(s.k, Number(e.target.value))}
            onDoubleClick={() => set(s.k, s.neutral)}
          />
        </Field>
      ))}
      {tempo !== 1 && slot > 0 && len - slot > 80 && (
        <p className="m-0 text-xs text-warning" role="status">
          At this speed the line takes {(len / 1000).toFixed(1)} s, but its slot is {(slot / 1000).toFixed(1)} s. It may run into the next line.
        </p>
      )}
    </div>
  )
}

const matcher = (ids?: string[], speakerId?: string) => (s: Segment) => (speakerId ? s.speaker_id === speakerId : !!ids?.includes(s.id))
const target = (ids?: string[], speakerId?: string) => (speakerId ? { speaker_id: speakerId } : { ids: ids ?? [] })

/** The same tweaks for many lines at once: all selected lines, or all lines of one speaker. Only sliders that were moved are applied. */
export function BatchTweaks({ ids, speakerId }: { ids?: string[]; speakerId?: string }) {
  const ctl = useStudio()
  const engine = useEngine()
  const [draft, setDraft] = useState<Draft>({})
  const [busy, setBusy] = useState(false)
  const count = useSel(ctl.store, (s) => s.segments.filter(matcher(ids, speakerId)).length)
  useEffect(() => setDraft({}), [speakerId])
  const moved = Object.keys(draft) as Key[]

  const finish = (msg: string, patch: (s: Segment) => Segment) => {
    const hit = ctl.s.segments.filter(matcher(ids, speakerId))
    ctl.replaceSegments(hit.map(patch)) // shown at once; the server copy follows
    ctl.refreshSegments()
    ctl.scheduleRemix()
    toast.success(`${msg} ${lines(hit.length)}.`)
    const first = hit.find((s) => s.has_audio)
    if (first) setTimeout(() => void engine.previewSegment(first.id), 150)
  }
  const apply = async () => {
    setBusy(true)
    try {
      if (draft.gain !== undefined && !(await ctl.post('/segments/bulk', { ...target(ids, speakerId), action: 'gain', value: { value: draft.gain } }))) return
      const fx: Record<string, number> = {}
      for (const k of FX_KEYS) if (draft[k] !== undefined) fx[k] = draft[k] as number
      if (Object.keys(fx).length && !(await ctl.post('/segments/bulk', { ...target(ids, speakerId), action: 'fx', value: fx }))) return
      const d = draft
      finish('Applied to', (s) => ({ ...s, gain_db: d.gain ?? s.gain_db, fx: { ...(s.fx ?? {}), ...fx } }))
      setDraft({})
    } finally {
      setBusy(false)
    }
  }
  const clear = async () => {
    setBusy(true)
    try {
      if (!(await ctl.post('/segments/bulk', { ...target(ids, speakerId), action: 'fx', value: { reset: true } }))) return
      if (!(await ctl.post('/segments/bulk', { ...target(ids, speakerId), action: 'gain', value: { value: 0 } }))) return
      finish('Removed the tweaks from', (s) => ({ ...s, gain_db: 0, fx: {} }))
      setDraft({})
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="mb-3 rounded-lg border border-s3 bg-s2/40 p-2.5" data-testid="batch-tweaks">
      <strong className="text-sm">Instant tweaks for {lines(count)}</strong>
      <p className="m-0 mb-2 text-xs text-faint">No Regenerate and no cost. Only the sliders you move are changed; the lines keep their other settings.</p>
      {SLIDERS.map((s) => (
        <Field key={s.k} label={`${s.label} ${draft[s.k] === undefined ? '(unchanged)' : s.fmt(draft[s.k] as number)}`} htmlFor={`bfx-${s.k}`}>
          <input
            id={`bfx-${s.k}`}
            type="range"
            className="w-full"
            min={s.min}
            max={s.max}
            step={s.step}
            value={draft[s.k] ?? s.neutral}
            onChange={(e) => setDraft({ ...draft, [s.k]: Number(e.target.value) })}
          />
        </Field>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={!moved.length || !count || busy} onClick={apply}>
          Apply to {lines(count)}
        </Button>
        <Button disabled={!count || busy} onClick={clear}>
          <RotateCcw size={12} /> Remove tweaks
        </Button>
      </div>
    </div>
  )
}

const PACES = ['slow', 'normal', 'fast']
const VOLUMES = ['whisper', 'normal', 'shout']

/** How the voice should act: intensity, pace, loudness of delivery. These are instructions to the voice service, so the lines are generated again. */
export function BatchActing({ ids, speakerId }: { ids?: string[]; speakerId?: string }) {
  const ctl = useStudio()
  const [v, setV] = useState({ intensity: '', pace: '', volume: '' })
  const [busy, setBusy] = useState(false)
  const count = useSel(ctl.store, (s) => s.segments.filter(matcher(ids, speakerId)).length)
  const value: Record<string, string | number> = {}
  if (v.intensity !== '') value.intensity = Number(v.intensity)
  if (v.pace) value.pace = v.pace
  if (v.volume) value.volume = v.volume
  const go = async () => {
    if (!(await confirm({ title: `Generate ${lines(count)} again?`, body: 'The voice is asked to act differently, so each line gets new audio from the voice service. This may cost money.', confirmLabel: 'Apply and regenerate' }))) return
    setBusy(true)
    try {
      if (!(await ctl.post('/segments/bulk', { ...target(ids, speakerId), action: 'acting', value }))) return
      const r = await ctl.post<{ count: number; job_id: string | null }>('/segments/bulk', { ...target(ids, speakerId), action: 'regenerate' })
      if (r?.job_id) ctl.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
      ctl.refreshSegments()
      toast.success(`Generating ${lines(r?.count ?? 0)}.`)
      setV({ intensity: '', pace: '', volume: '' })
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="mb-3 rounded-lg border border-s3 p-2.5" data-testid="batch-acting">
      <strong className="text-sm">Acting for {lines(count)}</strong>
      <p className="m-0 mb-2 text-xs text-faint">Intensity, pace and delivery volume tell the voice how to perform the line, so they need new audio (Regenerate). For an instant change use the sliders above.</p>
      <div className="grid grid-cols-3 gap-2">
        <Field label="Intensity" htmlFor="ba-int">
          <select id="ba-int" className="kt-select" value={v.intensity} onChange={(e) => setV({ ...v, intensity: e.target.value })}>
            <option value="">Keep</option>
            {[0, 1, 2, 3].map((n) => (
              <option key={n} value={n}>
                {n} of 3
              </option>
            ))}
          </select>
        </Field>
        <Field label="Pace" htmlFor="ba-pace">
          <select id="ba-pace" className="kt-select" value={v.pace} onChange={(e) => setV({ ...v, pace: e.target.value })}>
            <option value="">Keep</option>
            {PACES.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </Field>
        <Field label="Delivery" htmlFor="ba-vol">
          <select id="ba-vol" className="kt-select" value={v.volume} onChange={(e) => setV({ ...v, volume: e.target.value })}>
            <option value="">Keep</option>
            {VOLUMES.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </Field>
      </div>
      <Button disabled={!Object.keys(value).length || !count || busy} onClick={go}>
        Apply and regenerate {lines(count)}
      </Button>
    </div>
  )
}
