import { useEffect, useRef, useState } from 'react'
import { Play, RefreshCw, Sparkles } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import type { Delivery, Take } from '../../lib/types'
import { Button, Empty, Field } from '../../components/ui'
import { useStudio } from '../store'
import { useEngine } from '../ctx'
import { EMOTIONS, Section, usePrimary } from '../bits'

const PACES = ['slow', 'normal', 'fast']
const VOLUMES = ['whisper', 'normal', 'shout']

export default function DeliveryTab() {
  const ctl = useStudio()
  const engine = useEngine()
  const seg = usePrimary()
  const focusReq = useSel(ctl.store, (s) => s.focusReq)
  const firstTag = useRef<HTMLButtonElement>(null)
  const [raw, setRaw] = useState('')
  const [suggest, setSuggest] = useState<Delivery | null>(null)
  const [busy, setBusy] = useState(false)
  const [takes, setTakes] = useState<Take[]>([])

  useEffect(() => {
    if (focusReq?.what === 'tags') firstTag.current?.focus()
  }, [focusReq])
  useEffect(() => {
    setSuggest(null)
    if (!seg) return
    const ac = new AbortController()
    api.get<{ items: Take[] }>(`/projects/${ctl.pid}/segments/${seg.id}/takes`, { signal: ac.signal, quiet: true }).then((r) => setTakes(r.items)).catch(() => {})
    return () => ac.abort()
  }, [ctl, seg?.id, seg?.active_audio_id]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!seg) return <Empty title="No line selected">Select a line to set how it should be spoken.</Empty>
  const d = seg.delivery ?? {}
  const tags = d.tags ?? []
  const set = (p: Delivery) => ctl.queuePatch(seg.id, { delivery: { ...d, ...p, source: 'human' } })
  const toggle = (t: string) => set({ tags: tags.includes(t) ? tags.filter((x) => x !== t) : [...tags, t].slice(0, 6) })
  const addRaw = () => {
    const t = raw.trim().replace(/^\[|\]$/g, '').toLowerCase()
    if (t && !tags.includes(t)) set({ tags: [...tags, t].slice(0, 6) })
    setRaw('')
  }
  const ask = async () => {
    setBusy(true)
    const r = await api.post<{ delivery: Delivery }>(`/projects/${ctl.pid}/segments/${seg.id}/delivery/suggest`).catch(() => null)
    setBusy(false)
    if (r) setSuggest(r.delivery)
  }
  const cur = takes.findIndex((t) => t.active)
  const prev = cur > 0 ? takes[cur - 1] : takes.length > 1 ? takes[takes.length - 2] : null
  const active = cur >= 0 ? takes[cur] : null

  return (
    <div>
      <Section title="Emotion">
        <div className="mb-3" data-tagbox role="group" aria-label="Emotion and delivery tags">
          <div className="flex flex-wrap gap-1.5">
            {EMOTIONS.map((e, i) => (
              <button key={e} ref={i === 0 ? firstTag : undefined} className="kt-btn sm" aria-pressed={d.emotion === e} onClick={() => set({ emotion: e })}>
                {e}
              </button>
            ))}
          </div>
        </div>
        <p className="m-0 mb-2 text-xs text-faint">Emotion, intensity, pace and volume here tell the voice how to act, so they need Regenerate. For instant changes to loudness, pitch, tone and speed, use the tweaks in the Segment tab.</p>
        <Field label={`Intensity ${d.intensity ?? 1} of 3`} htmlFor="int">
          <input id="int" type="range" min="0" max="3" step="1" className="w-full" value={d.intensity ?? 1} onChange={(e) => set({ intensity: Number(e.target.value) })} />
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Pace" htmlFor="pace">
            <select id="pace" className="kt-select" value={d.pace ?? 'normal'} onChange={(e) => set({ pace: e.target.value })}>
              {PACES.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </Field>
          <Field label="Volume" htmlFor="vol">
            <select id="vol" className="kt-select" value={d.volume ?? 'normal'} onChange={(e) => set({ volume: e.target.value })}>
              {VOLUMES.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </Field>
        </div>
      </Section>

      <Section title="Tags added to the line">
        <div data-tagbox>
          <div className="mb-2 flex flex-wrap gap-1.5">
            {EMOTIONS.filter((e) => e !== 'neutral').map((e) => (
              <button key={e} className="kt-btn sm" aria-pressed={tags.includes(e)} onClick={() => toggle(e)}>
                [{e}]
              </button>
            ))}
          </div>
          <label className="kt-label" htmlFor="raw-tag">
            Raw provider tag
          </label>
          <div className="flex gap-2">
            <input id="raw-tag" className="kt-input mono" placeholder="[laughs]" value={raw} onChange={(e) => setRaw(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), addRaw())} />
            <Button onClick={addRaw} disabled={!raw.trim()}>
              Add
            </Button>
          </div>
          {tags.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {tags.map((t) => (
                <button key={t} className="kt-badge info" aria-label={`Remove tag ${t}`} onClick={() => toggle(t)}>
                  [{t}] x
                </button>
              ))}
            </div>
          )}
        </div>
        <Field label="Notes for the voice" htmlFor="dnotes">
          <textarea id="dnotes" lang="hi" className="kt-textarea mt-2" value={d.notes ?? ''} onChange={(e) => set({ notes: e.target.value })} />
        </Field>
      </Section>

      <Section title="AI suggestion">
        <Button busy={busy} onClick={ask}>
          <Sparkles size={14} /> Suggest delivery
        </Button>
        {suggest && (
          <div className="mt-2 rounded-r3 border border-s5 p-2 text-sm">
            <div>
              <strong>{suggest.emotion}</strong>, intensity {suggest.intensity}, pace {suggest.pace}, volume {suggest.volume}
              {suggest.tags?.length ? `, tags ${suggest.tags.map((t) => `[${t}]`).join(' ')}` : ''}
            </div>
            {suggest.notes && <div className="text-muted">{suggest.notes}</div>}
            <div className="mt-2 flex gap-2">
              <Button
                size="sm"
                variant="primary"
                onClick={() => {
                  ctl.queuePatch(seg.id, { delivery: { ...suggest, source: 'ai' } })
                  setSuggest(null)
                }}
              >
                Apply
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSuggest(null)}>
                Ignore
              </Button>
            </div>
          </div>
        )}
      </Section>

      <Section title="Generate and compare">
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" action="dub.save_regen" onClick={() => void ctl.regenerate([seg.id])}>
            <RefreshCw size={14} /> Regenerate
          </Button>
          <Button disabled={!active} onClick={() => active && void engine.previewUrl(active.url)}>
            <Play size={14} /> Current take
          </Button>
          <Button disabled={!prev || prev.active} onClick={() => prev && void engine.previewUrl(prev.url)}>
            <Play size={14} /> Previous take
          </Button>
        </div>
      </Section>
    </div>
  )
}
