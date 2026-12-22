import { useCallback, useEffect, useRef, useState } from 'react'
import { Check, Lock, LockOpen, MessageSquareWarning, Play, RefreshCw, Undo2, Upload } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import type { Comment, Revision, Segment, Speaker, Take, Voice } from '../../lib/types'
import { Button, Empty, Field } from '../../components/ui'
import { ago, tc } from '../../lib/format'
import { toast } from '../../state/ui'
import { useStudio } from '../store'
import { useEngine } from '../ctx'
import { Section, WordDiff, num, useAiOnly, useMyVoices, usePrimary } from '../bits'
import { BatchActing, BatchTweaks, InstantTweaks } from '../tweaks'
import { LibraryVoiceButton } from '../libraryVoice'
import { LineStatusBadge, lineTag } from '../lineStatus'

const OWN = '__own__' // clears the line's own voice, so the speaker's voice is used

/** The first choice of "Voice for this line": the voice this line's speaker really uses, by name. */
export function speakerVoiceLabel(spk: Speaker | undefined, voices: Voice[]): string {
  if (!spk) return "Speaker's voice (no speaker on this line)"
  const name = spk.voice?.name || (spk.voice_id ? voices.find((v) => v.id === spk.voice_id)?.name : '')
  if (name) return `${name} (${spk.name}'s voice)`
  return `${spk.name}'s voice (no voice chosen yet)`
}

/** A voice chosen for just this line that is not in your voice list: name it if another speaker uses it. */
function otherVoiceName(id: string, speakers: Speaker[]): string {
  const v = speakers.find((s) => s.voice?.id === id)?.voice
  return v ? `${v.name} (${v.source})` : 'Voice chosen for this line'
}

function Bulk() {
  const ctl = useStudio()
  const sel = useSel(ctl.store, (s) => s.selected)
  const tracks = useSel(ctl.store, (s) => s.tracks)
  const voices = useMyVoices()
  const ids = [...sel]
  const aiOnly = useAiOnly()
  const bulk = async (action: string, value?: unknown) => {
    const r = await ctl.bulk({ ids }, action, { value })
    if (r) {
      toast.success(action === 'regenerate' ? `Generating voice for ${r.count} lines.` : `Updated ${r.count} lines.`)
      ctl.refreshSegments()
    }
  }
  return (
    <div className="p-3">
      <h3 className="mt-0">{ids.length} lines selected</h3>
      <div className="mb-3 flex flex-wrap gap-2">
        {!aiOnly && (
          <Button variant="primary" onClick={() => bulk('approve')}>
            <Check size={14} /> Approve all
          </Button>
        )}
        <Button variant={aiOnly ? 'primary' : undefined} onClick={() => bulk('regenerate')}>
          <RefreshCw size={14} /> Regenerate voice
        </Button>
      </div>
      <BatchTweaks ids={ids} />
      <BatchActing ids={ids} />
      <Field label="Move to track" htmlFor="bulk-track">
        <select id="bulk-track" className="kt-select" defaultValue="" onChange={(e) => e.target.value && bulk('track', e.target.value)}>
          <option value="">Choose a track</option>
          {tracks.map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Apply a voice to all selected lines" htmlFor="bulk-voice">
        <select
          id="bulk-voice"
          className="kt-select"
          defaultValue=""
          onChange={(e) => e.target.value && bulk('voice', e.target.value === OWN ? null : e.target.value)}
        >
          <option value="">Choose a voice</option>
          <option value={OWN}>Speaker's own voice</option>
          {voices.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name} ({v.source})
            </option>
          ))}
        </select>
        <LibraryVoiceButton onPick={(v) => bulk('voice', v.id)} />
      </Field>
      <Field label="Line kind" htmlFor="bulk-kind">
        <select id="bulk-kind" className="kt-select" defaultValue="" onChange={(e) => e.target.value && bulk('kind', e.target.value)}>
          <option value="">Choose a kind</option>
          <option value="dialogue">Dialogue</option>
          <option value="background_voice">Background voice</option>
          <option value="effort_non_speech">Effort / non-speech</option>
        </select>
      </Field>
    </div>
  )
}

function Timing({ seg }: { seg: Segment }) {
  const ctl = useStudio()
  return (
    <div className="grid grid-cols-2 gap-2">
      <Field label="Start (s)" htmlFor="t-start">
        <input id="t-start" className="kt-input mono" type="number" step="0.01" min="0" value={seg.start.toFixed(2)} onChange={(e) => ctl.queuePatch(seg.id, { start: num(e.target.value, seg.start) })} />
      </Field>
      <Field label="End (s)" htmlFor="t-end">
        <input id="t-end" className="kt-input mono" type="number" step="0.01" min="0" value={seg.end.toFixed(2)} onChange={(e) => ctl.queuePatch(seg.id, { end: num(e.target.value, seg.end) })} />
      </Field>
    </div>
  )
}

function Takes({ seg }: { seg: Segment }) {
  const ctl = useStudio()
  const engine = useEngine()
  const [takes, setTakes] = useState<Take[]>([])
  const load = useCallback(() => {
    api.get<{ items: Take[] }>(`/projects/${ctl.pid}/segments/${seg.id}/takes`, { quiet: true }).then((r) => setTakes(r.items)).catch(() => {})
  }, [ctl, seg.id])
  useEffect(load, [load, seg.active_audio_id])
  if (!takes.length) return <p className="m-0 text-muted">No takes yet. Press Regenerate to make one.</p>
  return (
    <ul className="m-0 list-none space-y-1 p-0">
      {takes.map((t, i) => (
        <li key={t.id} className="flex items-center gap-2 rounded-r2 bg-s2 px-2 py-1">
          <Button size="sm" icon aria-label={`Play take ${i + 1}`} onClick={() => void engine.previewUrl(t.url)}>
            <Play size={12} />
          </Button>
          <span className="flex-1 text-xs">
            Take {i + 1}: {t.label || t.source} <span className="text-faint">{t.duration.toFixed(1)} s</span>
          </span>
          {t.active ? (
            <span className="kt-badge ok">in use</span>
          ) : (
            <Button
              size="sm"
              onClick={async () => {
                if (await ctl.switchTake(seg.id, t.audio_id)) load()
              }}
            >
              Use this
            </Button>
          )}
        </li>
      ))}
    </ul>
  )
}

function History({ seg }: { seg: Segment }) {
  const ctl = useStudio()
  const [items, setItems] = useState<Revision[]>([])
  const load = useCallback(() => {
    api.get<{ items: Revision[] }>(`/projects/${ctl.pid}/segments/${seg.id}/history`, { quiet: true }).then((r) => setItems(r.items)).catch(() => {})
  }, [ctl, seg.id])
  useEffect(load, [load, seg.revision])
  return (
    <>
      <Button
        size="sm"
        className="mb-2"
        onClick={async () => {
          await ctl.flushNow()
          const r = await ctl.post<Segment>(`/segments/${seg.id}/undo`)
          if (r) ctl.replaceSegment(r)
        }}
      >
        <Undo2 size={13} /> Undo last change
      </Button>
      {!items.length && <p className="m-0 text-muted">No changes yet.</p>}
      <ul className="m-0 max-h-60 list-none space-y-2 overflow-auto p-0">
        {items.map((r) => (
          <li key={r.revision} className="rounded-r2 bg-s2 p-2 text-xs">
            <div className="flex items-center justify-between text-faint">
              <span>
                Revision {r.revision} {r.reason && `, ${r.reason}`}
              </span>
              <span>{ago(r.created_at)}</span>
            </div>
            {r.diff.length > 0 ? <WordDiff diff={r.diff} /> : <div className="text-muted">{Object.keys(r.after).join(', ') || 'created'}</div>}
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
                Revert to before this
              </Button>
            )}
          </li>
        ))}
      </ul>
    </>
  )
}

function Comments({ seg }: { seg: Segment }) {
  const ctl = useStudio()
  const [items, setItems] = useState<Comment[]>([])
  const [text, setText] = useState('')
  const load = useCallback(() => {
    api.get<{ items: Comment[] }>(`/projects/${ctl.pid}/comments`, { params: { segment_id: seg.id }, quiet: true }).then((r) => setItems(r.items)).catch(() => {})
  }, [ctl, seg.id])
  useEffect(load, [load])
  return (
    <>
      <ul className="m-0 mb-2 list-none space-y-1.5 p-0">
        {items.map((c) => (
          <li key={c.id} className={`rounded-r2 bg-s2 p-2 text-xs ${c.resolved ? 'opacity-60' : ''}`}>
            <div className="flex justify-between text-faint">
              <span>
                {c.user} {c.kind === 'change_request' && <span className="kt-badge bad">change request</span>}
              </span>
              <span>{ago(c.created_at)}</span>
            </div>
            <div className="whitespace-pre-wrap text-sm">{c.body}</div>
            {!c.resolved && (
              <button className="kt-btn ghost sm" onClick={async () => (await api.post(`/projects/${ctl.pid}/comments/${c.id}/resolve`), load())}>
                Resolve
              </button>
            )}
          </li>
        ))}
        {!items.length && <li className="text-muted">No comments yet.</li>}
      </ul>
      <div className="flex gap-2">
        <input className="kt-input" dir="auto" aria-label="Add a comment" placeholder="Add a comment" value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && text.trim() && (void post())} />
        <Button disabled={!text.trim()} onClick={post}>
          Post
        </Button>
      </div>
    </>
  )
  async function post() {
    const r = await ctl.post(`/comments`, { segment_id: seg.id, body: text })
    if (r) {
      setText('')
      load()
    }
  }
}

export default function SegmentTab() {
  const aiOnly = useAiOnly()
  const ctl = useStudio()
  const engine = useEngine()
  const seg = usePrimary()
  const count = useSel(ctl.store, (s) => s.selected.size)
  const tracks = useSel(ctl.store, (s) => s.tracks)
  const speakers = useSel(ctl.store, (s) => s.speakers)
  const focusReq = useSel(ctl.store, (s) => s.focusReq)
  const voices = useMyVoices()
  const [req, setReq] = useState('')
  const reqRef = useRef<HTMLTextAreaElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)

  useEffect(() => {
    if (focusReq?.what === 'request') reqRef.current?.focus()
  }, [focusReq])

  if (count > 1) return <Bulk />
  if (!seg) return <Empty title="No line selected">Click a line in the list or the timeline to edit it. Press ? to see every keyboard shortcut.</Empty>

  const upload = async (f: File) => {
    setUploading(true)
    try {
      const fd = new FormData()
      fd.append('file', f)
      const r = await api.post<Segment>(`/projects/${ctl.pid}/segments/${seg.id}/audio`, fd)
      ctl.replaceSegment(r)
      toast.success('Your recording is now the voice for this line.')
    } catch {
      /* toast shown */
    } finally {
      setUploading(false)
    }
  }

  return (
    <div>
      <Section title="Line" aside={<LineStatusBadge seg={seg} aiOnly={aiOnly} />}>
        <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted">
          <span className="mono">
            {tc(seg.start)} - {tc(seg.end)}
          </span>
          <span>revision {seg.revision}</span>
          {seg.changed_since_approval && <span className="kt-badge warn">changed since approval</span>}
          {seg.audio_stale && !lineTag(seg, aiOnly).busy && lineTag(seg, aiOnly).label !== 'audio out of date' && <span className="kt-badge warn">audio out of date</span>}
          {seg.status_reason && <span className="text-faint">{seg.status_reason}</span>}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button disabled={!seg.has_audio} onClick={() => void engine.previewSegment(seg.id)}>
            <Play size={14} /> Play line
          </Button>
          <Button variant={aiOnly ? 'primary' : undefined} action="dub.save_regen" onClick={() => void ctl.regenerate([seg.id])}>
            <RefreshCw size={14} /> Regenerate
          </Button>
          {!aiOnly && (
            <Button variant="primary" action="dub.approve_next" onClick={() => void ctl.approve(seg.id)}>
              <Check size={14} /> Approve
            </Button>
          )}
          <Button aria-label={seg.locked ? 'Unlock line' : 'Lock line'} action="dub.lock" onClick={() => void ctl.lockToggle(seg.id)}>
            {seg.locked ? <Lock size={14} /> : <LockOpen size={14} />}
          </Button>
        </div>
      </Section>

      {!aiOnly && (
      <Section title="Request changes">
        <textarea ref={reqRef} className="kt-textarea" dir="auto" aria-label="What should change?" placeholder="What should change on this line?" value={req} onChange={(e) => setReq(e.target.value)} />
        <Button
          className="mt-2"
          action="dub.request_changes"
          disabled={!req.trim()}
          onClick={async () => {
            await ctl.requestChanges(seg.id, req)
            setReq('')
          }}
        >
          <MessageSquareWarning size={14} /> Send request
        </Button>
      </Section>
      )}

      <Section title="Voice and mix">
        <Field label="Voice for this line" htmlFor="vo" hint="The first choice is the voice the speaker uses. Pick another voice to use it for this line only.">
          <select id="vo" className="kt-select" value={seg.voice_override_id ?? ''} onChange={(e) => ctl.queuePatch(seg.id, { voice_override_id: e.target.value || null })}>
            <option value="">{speakerVoiceLabel(speakers.find((s) => s.id === seg.speaker_id), voices)}</option>
            {seg.voice_override_id && !voices.some((v) => v.id === seg.voice_override_id) && (
              <option value={seg.voice_override_id}>{otherVoiceName(seg.voice_override_id, speakers)}</option>
            )}
            {voices.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name} ({v.source})
              </option>
            ))}
          </select>
          <LibraryVoiceButton
            segmentId={seg.id}
            current={seg.voice_override_id}
            onPick={async (v) => {
              ctl.queuePatch(seg.id, { voice_override_id: v.id }, { immediate: true })
              await ctl.flushNow()
            }}
          />
        </Field>
        <InstantTweaks seg={seg} />
        <Field label={`Speed when the voice is generated ${seg.speed.toFixed(2)}x`} htmlFor="spd" hint="Needs Regenerate. For an instant speed change use Speed in the tweaks above.">
          <input id="spd" type="range" min="0.7" max="1.5" step="0.01" className="w-full" value={seg.speed} onChange={(e) => ctl.queuePatch(seg.id, { speed: num(e.target.value, 1) })} />
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Track" htmlFor="trk">
            <select id="trk" className="kt-select" value={seg.track_id ?? ''} onChange={(e) => ctl.queuePatch(seg.id, { track_id: e.target.value || null })}>
              {tracks.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Kind" htmlFor="knd">
            <select id="knd" className="kt-select" value={seg.kind} onChange={(e) => ctl.queuePatch(seg.id, { kind: e.target.value as Segment['kind'] })}>
              <option value="dialogue">Dialogue</option>
              <option value="background_voice">Background voice</option>
              <option value="effort_non_speech">Effort / non-speech</option>
            </select>
          </Field>
        </div>
        <Field label="Speaker" htmlFor="spk">
          <select id="spk" className="kt-select" value={seg.speaker_id ?? ''} onChange={(e) => ctl.queuePatch(seg.id, { speaker_id: e.target.value })}>
            {speakers.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </Field>
        <Timing seg={seg} />
      </Section>

      <Section title="Your own recording">
        <input ref={fileRef} type="file" accept="audio/*" className="hidden" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
        <Button busy={uploading} onClick={() => fileRef.current?.click()}>
          <Upload size={14} /> Upload audio for this line
        </Button>
        <p className="mb-0 mt-1 text-xs text-faint">Replaces the generated voice. The previous take stays available below.</p>
      </Section>

      <Section title="Takes (A/B)" aside={<span className="text-xs text-faint">Alt+T plays current vs previous</span>}>
        <Takes seg={seg} />
      </Section>
      <Section title="History">
        <History seg={seg} />
      </Section>
      <Section title="Comments">
        <Comments seg={seg} />
      </Section>
    </div>
  )
}
