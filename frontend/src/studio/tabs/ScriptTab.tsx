import { useCallback, useEffect, useRef, useState } from 'react'
import { ClipboardPaste, Copy, RefreshCw, Rocket, Scissors, Sparkles } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import type { DiffOp, Revision, Segment } from '../../lib/types'
import { BAND_COLOR, Button, Empty, FitMeter } from '../../components/ui'
import { ago, secs } from '../../lib/format'
import { toast } from '../../state/ui'
import { useStudio } from '../store'
import { Section, WordDiff, useDubLang, usePrimary } from '../bits'
import { useDebouncedValue } from '../hooks'

interface FitOut {
  est_ms: number
  slot_ms: number
  band: string
  chars: number
  words: number
  cps: number
  last_ms: number
  bad_tags: string[]
}
interface PasteOut {
  text: string
  diff: DiffOp[]
  bad_tags: string[]
  est_ms: number
  band: string
  est_cost_usd: number
}
interface Option {
  text: string
  est_ms: number
  band: string
  /** true when it lands in the length the AI was asked for (fills the slot for Shorten and Lengthen) */
  fits?: boolean
  /** how much of the slot it fills, in % */
  pct?: number
}
interface SuggestOut {
  options: Option[]
  message: string
  note?: string
  now_ms: number
  slot_ms: number
  target_ms?: [number, number]
}

const copy = (t: string) => navigator.clipboard?.writeText(t).then(() => toast.info('Copied.'), () => toast.warn('Could not copy. Select the text and copy it by hand.'))

function Revisions({ seg }: { seg: Segment }) {
  const ctl = useStudio()
  const [items, setItems] = useState<Revision[]>([])
  useEffect(() => {
    const ac = new AbortController()
    api
      .get<{ items: Revision[] }>(`/projects/${ctl.pid}/segments/${seg.id}/history`, { signal: ac.signal, quiet: true })
      .then((r) => setItems(r.items.filter((x) => 'translation' in x.after)))
      .catch(() => {})
    return () => ac.abort()
  }, [ctl, seg.id, seg.revision])
  if (!items.length) return <p className="m-0 text-muted">No earlier wording to show.</p>
  return (
    <ul className="m-0 list-none space-y-2 p-0">
      {items.slice(0, 8).map((r) => (
        <li key={r.revision} className="rounded-r2 bg-s2 p-2 text-xs">
          <div className="mb-1 flex justify-between text-faint">
            <span>Revision {r.revision}</span>
            <span>{ago(r.created_at)}</span>
          </div>
          <WordDiff diff={r.diff} />
          {r.revision < seg.revision && (
            <Button
              size="sm"
              variant="ghost"
              onClick={async () => {
                await ctl.flushNow()
                const o = await ctl.post<Segment>(`/segments/${seg.id}/revert`, { revision: r.revision - 1 })
                if (o) ctl.replaceSegment(o)
              }}
            >
              Revert to the wording before this
            </Button>
          )}
        </li>
      ))}
    </ul>
  )
}

export default function ScriptTab() {
  const ctl = useStudio()
  const dubLang = useDubLang()
  const seg = usePrimary()
  const focusReq = useSel(ctl.store, (s) => s.focusReq)
  const nextSeg = useSel(ctl.store, (s) => (seg ? s.segments.find((x) => x.start >= seg.end - 0.001 && x.id !== seg.id && x.speaker_id === seg.speaker_id) : undefined))
  const ta = useRef<HTMLTextAreaElement>(null)
  const [fit, setFit] = useState<FitOut | null>(null)
  const [paste, setPaste] = useState('')
  const [pv, setPv] = useState<PasteOut | null>(null)
  const [opts, setOpts] = useState<Option[]>([])
  const [aiNote, setAiNote] = useState<{ msg: string; note: string; nowMs: number; target?: [number, number] } | null>(null)
  const [ai, setAi] = useState<string | null>(null)
  const text = seg?.translation ?? ''
  const dText = useDebouncedValue(text, 350)

  useEffect(() => {
    if (focusReq?.what === 'text') ta.current?.focus()
  }, [focusReq, seg?.id])

  // live fit meter
  useEffect(() => {
    if (!seg) return
    const ac = new AbortController()
    api
      .post<FitOut>(`/projects/${ctl.pid}/segments/${seg.id}/fit`, { text: dText }, { signal: ac.signal, quiet: true })
      .then(setFit)
      .catch(() => {})
    return () => ac.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ctl, seg?.id, dText])

  useEffect(() => {
    setPv(null)
    setOpts([])
    setAiNote(null)
    setPaste('')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seg?.id])

  const preview = useCallback(
    async (t: string) => {
      if (!seg || !t.trim()) return
      const r = await api.post<PasteOut>(`/projects/${ctl.pid}/segments/${seg.id}/script/paste`, { text: t }).catch(() => null)
      if (r) setPv(r)
    },
    [ctl, seg],
  )
  // Ctrl+Shift+V: clipboard text arrives here and the diff is shown before anything is applied
  useEffect(() => {
    const h = (e: Event) => {
      const t = (e as CustomEvent<string>).detail
      setPaste(t)
      void preview(t)
    }
    ctl.bus.addEventListener('paste-target', h)
    return () => ctl.bus.removeEventListener('paste-target', h)
  }, [ctl, preview])

  if (!seg) return <Empty title="No line selected">Select a line to edit its translation.</Empty>

  const apply = async (regenerate: boolean) => {
    if (!pv) return
    if (await ctl.applyScript(seg.id, pv.text, regenerate)) {
      setPv(null)
      setPaste('')
      toast.success(regenerate ? 'Replaced. Generating the new voice.' : 'Replaced. Voice is out of date until you regenerate.')
    }
  }
  const suggest = async (mode: 'shorten' | 'lengthen' | 'rephrase') => {
    setAi(mode)
    setOpts([])
    setAiNote(null)
    const r = await api.post<SuggestOut>(`/projects/${ctl.pid}/segments/${seg.id}/script/suggest`, { mode }).catch(() => null)
    setAi(null)
    if (!r) return
    setOpts(r.options)
    setAiNote({ msg: r.message, note: r.note ?? '', nowMs: r.now_ms, target: r.target_ms })
  }
  /** Use one of the AI's options right away: no hidden preview, the new line is in the box at once. */
  const applyOption = async (o: Option, regenerate: boolean) => {
    if (!(await ctl.applyScript(seg.id, o.text, regenerate))) return
    setOpts([])
    setAiNote(null)
    toast.success(regenerate ? 'Line replaced. Generating the new voice.' : 'Line replaced. The voice is out of date until you regenerate.')
  }
  const plainLen = text.replace(/\[[^\]]*\]/g, '').length
  const words = text.replace(/\[[^\]]*\]/g, '').split(/\s+/).filter(Boolean).length
  const speedNeeded = fit && fit.slot_ms > 0 ? fit.est_ms / fit.slot_ms : 1
  const gap = nextSeg ? Math.max(0, nextSeg.start - seg.end) : Math.max(0, (ctl.s.project?.duration ?? seg.end) - seg.end)

  return (
    <div>
      <Section title="Source and target">
        <div className="mb-3">
          <div className="mb-1 flex items-center justify-between">
            <span className="kt-label !mb-0">Source line</span>
            <Button size="sm" variant="ghost" icon aria-label="Copy source text" onClick={() => copy(seg.text)}>
              <Copy size={12} />
            </Button>
          </div>
          <div className="kt-card whitespace-pre-wrap p-2 text-muted">{seg.text || <i className="text-faint">no source text</i>}</div>
          {Object.entries(seg.extra_translations ?? {}).map(([l, t]) => (
            <div key={l} className="mt-1 text-xs text-faint">
              {l.toUpperCase()} reference: {t}
            </div>
          ))}
        </div>
        <div>
          <div className="mb-1 flex items-center justify-between">
            <label className="kt-label !mb-0" htmlFor="target-text">
              Target line
            </label>
            <span className="flex items-center gap-1">
              <span className="mono text-xs text-faint">
                {plainLen} chars, {words} words, slot {secs(seg.fit.slot_ms)}
              </span>
              <Button size="sm" variant="ghost" icon aria-label="Copy target text" onClick={() => copy(text)}>
                <Copy size={12} />
              </Button>
            </span>
          </div>
          <textarea
            id="target-text"
            ref={ta}
            lang={dubLang} dir="auto"
            className="kt-textarea deva min-h-28 text-base"
            value={text}
            onChange={(e) => ctl.queuePatch(seg.id, { translation: e.target.value })}
            placeholder="Write the translation. Voice tags look like [laughs]."
          />
          {fit?.bad_tags?.length ? <p className="m-0 mt-1 text-xs text-danger">These tags look wrong: {fit.bad_tags.join(', ')}. Tags look like [laughs].</p> : null}
        </div>
      </Section>

      <Section title="Fit meter">
        <FitMeter band={fit?.band ?? seg.fit.band} est={fit?.est_ms ?? seg.fit.est_ms} slot={fit?.slot_ms ?? seg.fit.slot_ms} measured={seg.audio_stale ? 0 : seg.fit.measured_ms} />
        <dl className="m-0 mt-2 grid grid-cols-3 gap-2 text-center text-xs">
          <div className="rounded-r2 bg-s2 p-1.5">
            <dt className="text-faint">Original slot</dt>
            <dd className="mono m-0 text-sm">{secs(fit?.slot_ms ?? seg.fit.slot_ms)}</dd>
          </div>
          <div className="rounded-r2 bg-s2 p-1.5" style={{ outline: `1px solid ${BAND_COLOR[fit?.band ?? 'none']}` }}>
            <dt className="text-faint">Estimated now</dt>
            <dd className="mono m-0 text-sm">{secs(fit?.est_ms ?? 0)}</dd>
          </div>
          <div className="rounded-r2 bg-s2 p-1.5">
            <dt className="text-faint">Last generated</dt>
            <dd className="mono m-0 text-sm">{fit?.last_ms ? secs(fit.last_ms) : 'none'}</dd>
          </div>
        </dl>
        <p className="mb-2 mt-2 text-xs text-muted">
          {fit?.band === 'green' && 'Fits the slot.'}
          {fit?.band === 'amber' && 'Only fits with a speed-up. Shorten the line, or speed up within the allowed range.'}
          {fit?.band === 'red' && 'Too far from the slot. Shorten or lengthen the line, or use one of the fixes below.'}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={!fit || Math.abs(speedNeeded - 1) < 0.02} onClick={() => ctl.queuePatch(seg.id, { speed: Math.max(0.7, Math.min(1.5, +speedNeeded.toFixed(2))) })}>
            Set speed to {Math.max(0.7, Math.min(1.5, speedNeeded)).toFixed(2)}x
          </Button>
          <Button size="sm" disabled={!fit || fit.est_ms <= fit.slot_ms || gap < 0.05} onClick={() => ctl.queuePatch(seg.id, { end: +(seg.end + Math.min(gap, (fit!.est_ms - fit!.slot_ms) / 1000)).toFixed(3) })}>
            Extend into the gap ({gap.toFixed(1)} s free)
          </Button>
          <Button size="sm" onClick={() => void ctl.splitAt(seg.id, (seg.start + seg.end) / 2)}>
            <Scissors size={12} /> Split line
          </Button>
        </div>
      </Section>

      <Section title="AI help" aside={<span className="text-xs text-faint">Suggestions only</span>}>
        <div className="flex flex-wrap gap-2">
          {(['shorten', 'lengthen', 'rephrase'] as const).map((m) => (
            <Button key={m} size="sm" busy={ai === m} disabled={!text.trim()} onClick={() => suggest(m)}>
              <Sparkles size={12} /> {m[0].toUpperCase() + m.slice(1)}
            </Button>
          ))}
          <Button
            size="sm"
            variant={seg.audio_stale ? 'primary' : undefined}
            disabled={!text.trim()}
            title="Makes new audio for the text in the Target line now. This uses the voice service, which is paid."
            onClick={() => void ctl.regenerate([seg.id])}
          >
            <RefreshCw size={12} /> Regenerate
          </Button>
        </div>
        {ai && <div className="mt-2 text-xs text-muted" role="status">The AI is writing options for this line...</div>}
        {aiNote?.msg && !ai && (
          <div className="mt-2 rounded-r2 bg-s2 p-2 text-xs text-muted" role="status">
            {aiNote.msg}
          </div>
        )}
        {opts.length > 0 && (
          <div className="mt-2 text-xs text-muted">
            Now about {secs(aiNote?.nowMs ?? 0)}, the slot is {secs(seg.end * 1000 - seg.start * 1000)}
            {aiNote?.target ? `, aiming for ${secs(aiNote.target[0])} to ${secs(aiNote.target[1])}` : ''}. "Use this" puts the text in the
            Target line and updates the fit bar without making audio. "Regenerate" makes the audio. "Use and regenerate" does both.
          </div>
        )}
        {aiNote?.note && !ai && opts.length > 0 && (
          <div className="mt-2 rounded-r2 bg-s2 p-2 text-xs text-muted" role="status">
            {aiNote.note}
          </div>
        )}
        {opts.length > 0 && (
          <ul className="m-0 mt-2 list-none space-y-1.5 p-0" aria-label="Suggestions">
            {opts.map((o, i) => (
              <li key={i} className="flex items-start gap-2 rounded-r2 bg-s2 p-2">
                <div className="min-w-0 flex-1">
                  <div lang={dubLang} dir="auto" className="deva">
                    {o.text}
                  </div>
                  <div className="mono text-xs" style={{ color: BAND_COLOR[o.fits === false ? 'amber' : o.band] }}>
                    about {secs(o.est_ms)}
                    {o.pct != null ? `, fills ${o.pct}% of the slot` : ''}
                    {o.fits === true ? ' (fits)' : o.fits === false ? ' (closest found)' : ` (${o.band})`}
                  </div>
                </div>
                <div className="flex shrink-0 flex-col gap-1">
                  <Button size="sm" onClick={() => void applyOption(o, false)}>
                    Use this
                  </Button>
                  <Button size="sm" variant="primary" onClick={() => void applyOption(o, true)}>
                    Use and regenerate
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Paste a replacement" aside={<span className="text-xs text-faint">Ctrl+Shift+V</span>}>
        <textarea lang={dubLang} dir="auto" className="kt-textarea deva" aria-label="Replacement text" placeholder="Paste a shorter or longer line written elsewhere" value={paste} onChange={(e) => setPaste(e.target.value)} />
        <Button className="mt-2" size="sm" disabled={!paste.trim()} onClick={() => preview(paste)}>
          <ClipboardPaste size={12} /> Show differences
        </Button>
        {pv && (
          <div className="mt-2 rounded-r3 border border-s5 p-2" aria-live="polite">
            <WordDiff diff={pv.diff} />
            <div className="mono mt-1 text-xs text-muted">
              about {secs(pv.est_ms)} <span style={{ color: BAND_COLOR[pv.band] }}>({pv.band})</span>, voice cost about ${pv.est_cost_usd.toFixed(4)}
            </div>
            {pv.bad_tags.length > 0 && <div className="text-xs text-danger">Tags to check: {pv.bad_tags.join(', ')}</div>}
            <div className="mt-2 flex gap-2">
              <Button size="sm" onClick={() => apply(false)}>
                Apply
              </Button>
              <Button size="sm" variant="primary" onClick={() => apply(true)}>
                <Rocket size={12} /> Apply and regenerate
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setPv(null)}>
                Discard
              </Button>
            </div>
          </div>
        )}
      </Section>

      <Section title="Revisions">
        <Revisions seg={seg} />
      </Section>
    </div>
  )
}
