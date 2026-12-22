import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { ArrowLeft, ArrowRight, Check, MessageSquareWarning, Send, Upload } from 'lucide-react'
import { api, isAbort } from '../lib/api'
import { useFetch } from '../lib/hooks'
import type { Comment, Page, Project, Segment } from '../lib/types'
import { Button, Empty, ErrorNote, FitMeter, ProgressBar, SegStatusBadge, Skeleton, StateBadge } from '../components/ui'
import MiniWave from '../components/MiniWave'
import { ago, tc } from '../lib/format'
import { confirm, toast } from '../state/ui'
import { useAuth } from '../state/auth'

function ProjectPicker() {
  const { data, loading, error, reload } = useFetch<Page<Project>>('/projects', { page_size: 50 })
  return (
    <div className="mx-auto max-w-3xl p-4 sm:p-6">
      <h1 className="mt-0 font-display text-2xl font-semibold">My queue</h1>
      {error && <ErrorNote error={error} retry={reload} />}
      {loading && !data && <Skeleton className="h-24" />}
      {data && !data.items.length && <Empty title="Nothing assigned yet">When a coordinator assigns you lines, the project shows up here.</Empty>}
      <ul className="m-0 grid list-none gap-3 p-0">
        {data?.items.map((p) => (
          <li key={p.id}>
            <Link to={`/work/${p.id}`} className="kt-card flex flex-wrap items-center gap-3 p-4 text-text no-underline hover:border-accent">
              <strong className="flex-1">{p.name}</strong>
              <StateBadge state={p.state} />
              <span className="text-sm text-muted">
                {p.source_lang} to {p.dub_lang}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  )
}

export default function Linguist() {
  const { id } = useParams()
  return id ? <Queue key={id} id={id} /> : <ProjectPicker />
}

function Queue({ id }: { id: string }) {
  const nav = useNavigate()
  const { user, isStaff } = useAuth()
  const { data: project } = useFetch<Project>(`/projects/${id}`)
  const [items, setItems] = useState<Segment[] | null>(null)
  const [err, setErr] = useState('')
  const [idx, setIdx] = useState(0)
  const [text, setText] = useState('')
  const [dirty, setDirty] = useState(false)
  const [audio, setAudio] = useState<string | null>(null)
  const [comments, setComments] = useState<Comment[]>([])
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<Page<Segment>>(`/projects/${id}/segments`, { params: { mine: !isStaff, page_size: 500 }, quiet: true })
      setItems(r.items)
      setErr('')
    } catch (e) {
      if (!isAbort(e)) setErr((e as Error).message)
    }
  }, [id, isStaff])
  useEffect(() => {
    void load()
  }, [load])

  const seg = items?.[idx]
  useEffect(() => {
    if (!seg) return
    setText(seg.translation)
    setDirty(false)
    setNote('')
    setAudio(null)
    const ac = new AbortController()
    if (seg.has_audio) api.get<{ url: string }>(`/projects/${id}/segments/${seg.id}/audio-url`, { signal: ac.signal, quiet: true }).then((r) => setAudio(r.url)).catch(() => {})
    api.get<{ items: Comment[] }>(`/projects/${id}/comments`, { params: { segment_id: seg.id }, signal: ac.signal, quiet: true }).then((r) => setComments(r.items)).catch(() => {})
    return () => ac.abort()
  }, [seg?.id, seg?.active_audio_id, id]) // eslint-disable-line react-hooks/exhaustive-deps

  const done = useMemo(() => (items ?? []).filter((s) => s.status === 'approved' || s.status === 'audio_rendered').length, [items])
  const replace = (s: Segment) => setItems((a) => a?.map((x) => (x.id === s.id ? s : x)) ?? a)

  const save = async (): Promise<Segment | null> => {
    if (!seg || !dirty) return seg ?? null
    try {
      const s = await api.patch<Segment>(`/projects/${id}/segments/${seg.id}`, { translation: text, revision: seg.revision })
      replace(s)
      setDirty(false)
      return s
    } catch (e) {
      if ((e as { code?: string }).code === 'revision_conflict') await load()
      return null
    }
  }
  const go = (d: number) => items && setIdx((i) => Math.max(0, Math.min(items.length - 1, i + d)))
  const approve = async () => {
    if (!seg) return
    setBusy(true)
    const saved = await save()
    if (dirty && !saved) return setBusy(false)
    try {
      replace(await api.post<Segment>(`/projects/${id}/segments/${seg.id}/approve`))
      go(1)
    } catch {
      /* toast */
    }
    setBusy(false)
  }
  const requestChange = async () => {
    if (!seg || !note.trim()) return
    try {
      replace(await api.post<Segment>(`/projects/${id}/segments/${seg.id}/request-changes`, { body: note }))
      toast.success('Change request sent.')
      setNote('')
      go(1)
    } catch {
      /* toast */
    }
  }
  const comment = async () => {
    if (!seg || !note.trim()) return
    await api.post(`/projects/${id}/comments`, { segment_id: seg.id, body: note }).catch(() => null)
    setNote('')
    const r = await api.get<{ items: Comment[] }>(`/projects/${id}/comments`, { params: { segment_id: seg.id }, quiet: true }).catch(() => null)
    if (r) setComments(r.items)
  }
  const upload = async (f: File) => {
    if (!seg) return
    const fd = new FormData()
    fd.append('file', f)
    try {
      replace(await api.post<Segment>(`/projects/${id}/segments/${seg.id}/audio`, fd))
      toast.success('Recording attached to this line.')
    } catch {
      /* toast */
    }
  }
  const submit = async () => {
    await save()
    if (!(await confirm({ title: 'Submit your batch?', body: 'Your reviewed lines go to the coordinator. You can still reopen lines if they ask for changes.', confirmLabel: 'Submit' }))) return
    const r = await api.post<{ submitted: number; still_open: number }>(`/projects/${id}/submit`).catch(() => null)
    if (r) {
      toast.success(`Submitted ${r.submitted} lines.`)
      void load()
    }
  }

  if (err) return <ErrorNote error={err} retry={load} />
  if (!items) return <div className="mx-auto max-w-3xl space-y-3 p-4"><Skeleton className="h-10" /><Skeleton className="h-48" /></div>
  if (!items.length) return <Empty title="No lines assigned to you" action={<Button onClick={() => nav('/work')}>Back</Button>}>Ask the coordinator to assign you lines in {project?.name ?? 'this project'}.</Empty>

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-3 p-3 pb-28 sm:p-6">
      <div className="flex flex-wrap items-center gap-2">
        <Link to="/work" className="kt-btn ghost icon no-underline" aria-label="Back to my queue">
          <ArrowLeft size={16} />
        </Link>
        <h1 className="m-0 min-w-0 flex-1 truncate font-display text-xl font-semibold">{project?.name}</h1>
        <Button size="sm" variant="primary" onClick={submit}>
          <Send size={13} /> Submit batch
        </Button>
      </div>
      <div>
        <div className="mb-1 flex justify-between text-xs text-muted">
          <span>
            Line {idx + 1} of {items.length}
          </span>
          <span>{done} approved</span>
        </div>
        <ProgressBar value={items.length ? done / items.length : 0} label="Your progress" />
      </div>

      {seg && (
        <article className="kt-card flex flex-col gap-3 p-4" aria-label={`Line ${idx + 1}`}>
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
            <span className="kt-badge">{seg.speaker}</span>
            <span className="mono">
              {tc(seg.start)} - {tc(seg.end)}
            </span>
            <SegStatusBadge status={seg.status} />
            {seg.changed_since_approval && <span className="kt-badge warn">changed since approval</span>}
          </div>
          <div>
            <div className="kt-label">Source ({project?.source_lang})</div>
            <p lang={project?.source_lang} dir="auto" className="m-0 whitespace-pre-wrap text-base">{seg.text}</p>
          </div>
          <div>
            <label className="kt-label" htmlFor="lg-target">
              Target ({project?.dub_lang})
            </label>
            <textarea
              id="lg-target"
              lang={project?.dub_lang}
              dir="auto"
              className="kt-textarea deva min-h-28 text-lg"
              value={text}
              onChange={(e) => (setText(e.target.value), setDirty(true))}
              onBlur={() => void save()}
            />
            <FitMeter band={seg.fit.band} est={seg.fit.est_ms} slot={seg.fit.slot_ms} measured={seg.audio_stale ? 0 : seg.fit.measured_ms} />
            <div className="mono mt-1 text-xs text-faint">
              about {(seg.fit.est_ms / 1000).toFixed(1)} s in a {(seg.fit.slot_ms / 1000).toFixed(1)} s slot
            </div>
          </div>
          <MiniWave url={audio} />
          <div>
            <label className="kt-label" htmlFor="lg-note">
              Comment or change request
            </label>
            <textarea id="lg-note" dir="auto" className="kt-textarea" value={note} onChange={(e) => setNote(e.target.value)} />
            <div className="mt-2 flex flex-wrap gap-2">
              <Button onClick={comment} disabled={!note.trim()}>
                Comment
              </Button>
              <Button onClick={requestChange} disabled={!note.trim()}>
                <MessageSquareWarning size={14} /> Request change
              </Button>
              <input ref={fileRef} type="file" accept="audio/*" className="hidden" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
              <Button onClick={() => fileRef.current?.click()}>
                <Upload size={14} /> Upload audio
              </Button>
            </div>
          </div>
          {comments.length > 0 && (
            <ul className="m-0 list-none space-y-1 p-0 text-sm">
              {comments.map((c) => (
                <li key={c.id} className="rounded-r2 bg-s2 p-2">
                  <span className="text-xs text-faint">
                    {c.user}, {ago(c.created_at)}
                  </span>
                  <div>{c.body}</div>
                </li>
              ))}
            </ul>
          )}
        </article>
      )}

      <div className="fixed inset-x-0 bottom-0 z-20 flex items-center gap-2 border-t border-s4 bg-s1 p-3 sm:static sm:border-0 sm:bg-transparent sm:p-0">
        <Button size="md" className="h-11" onClick={() => go(-1)} disabled={idx === 0} aria-label="Previous line">
          <ArrowLeft size={16} />
        </Button>
        <Button variant="primary" className="h-11 flex-1" busy={busy} onClick={approve} disabled={!!seg && !text.trim()}>
          <Check size={16} /> Approve{idx < items.length - 1 ? ' and next' : ''}
        </Button>
        <Button className="h-11" onClick={() => go(1)} disabled={idx >= items.length - 1} aria-label="Next line">
          <ArrowRight size={16} />
        </Button>
      </div>
      <span className="sr-only">{user?.name}</span>
    </div>
  )
}
