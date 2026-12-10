import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { AlertCircle, CheckCircle2, ChevronDown, Circle, Loader2, RotateCcw, XCircle } from 'lucide-react'
import { api } from '../lib/api'
import { useFetch } from '../lib/hooks'
import { useProjectEvents } from '../lib/events'
import type { Project, StepsResponse } from '../lib/types'
import { Button, ErrorNote, ProgressBar, Skeleton, StateBadge } from '../components/ui'
import { useAuth } from '../state/auth'
import { confirm, toast } from '../state/ui'

export default function Processing() {
  const { id } = useParams()
  const nav = useNavigate()
  const { isStaff } = useAuth()
  const { data: project, reload: reloadProject } = useFetch<Project>(`/projects/${id}`)
  const { data, error, reload, setData } = useFetch<StepsResponse>(`/projects/${id}/steps`)
  const [now, setNow] = useState(Date.now())
  const started = useRef<number | null>(null)
  const [showDetails, setShowDetails] = useState(false)

  // live updates: patch the step in place for progress frames, refetch on structural events
  const refetch = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(refetch.current), [])
  useProjectEvents(id, (e) => {
    if (e.type === 'progress' || e.type === 'step') {
      setData((d) =>
        d
          ? {
              ...d,
              steps: d.steps.map((s) =>
                s.step === e.data.step ? { ...s, progress: e.data.progress ?? s.progress, message: e.data.message ?? s.message, status: e.data.status ?? (s.status === 'pending' ? 'running' : s.status) } : s,
              ),
            }
          : d,
      )
    }
    if (e.type !== 'progress') {
      clearTimeout(refetch.current)
      refetch.current = setTimeout(() => {
        reload()
        reloadProject()
      }, 250)
    }
  })
  // safety net: poll every 4 s so a dropped stream never leaves the page stale
  useEffect(() => {
    const t = setInterval(() => {
      setNow(Date.now())
      if (document.visibilityState === 'visible') reload()
    }, 4000)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id])

  const steps = data?.steps ?? []
  const state = data?.state ?? project?.state
  const running = data?.job?.status === 'running' || data?.job?.status === 'queued'
  const doneN = steps.filter((s) => s.status === 'done' || s.status === 'skipped').length
  const cur = steps.find((s) => s.status === 'running')
  const frac = steps.length ? (doneN + (cur?.progress ?? 0)) / steps.length : 0
  if (running && started.current === null) started.current = Date.now()
  const eta = started.current && frac > 0.05 && frac < 1 ? Math.round(((now - started.current) / 1000) * ((1 - frac) / frac)) : null
  const failed = steps.find((s) => s.status === 'failed' || s.status === 'error')
  const detailsOpen = showDetails || !!failed // a failure always shows where it happened

  const cancel = async () => {
    if (!data?.job || !(await confirm({ title: 'Cancel processing?', body: 'Work already finished is kept. You can start again from any step.', confirmLabel: 'Cancel job', danger: true }))) return
    await api.post(`/projects/${id}/jobs/${data.job.id}/cancel`)
    toast.info('Cancelling. This takes a moment.')
    reload()
  }
  const rerun = useCallback(
    async (from: string) => {
      await api.post(`/projects/${id}/jobs`, { from_step: from, force: true })
      toast.success('Started again.')
      started.current = null
      reload()
      reloadProject()
    },
    [id, reload, reloadProject],
  )

  return (
    <div className="mx-auto max-w-3xl p-4 sm:p-6">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="m-0 mr-auto font-display text-2xl font-semibold">{project?.name ?? <Skeleton className="inline-block h-7 w-48" />}</h1>
        {state && <StateBadge state={state} />}
      </div>

      {state === 'in_review' || state === 'qc_blocked' || state === 'exported' ? (
        <div className="kt-card mb-4 flex flex-wrap items-center gap-3 border-accent p-4">
          <CheckCircle2 className="text-success" aria-hidden />
          <div className="flex-1">
            <strong>{state === 'in_review' ? 'Ready for review' : state === 'qc_blocked' ? 'Quality checks found blockers' : 'Exported'}</strong>
            <div className="text-muted">{state === 'in_review' ? 'The draft is ready. Open the studio to review and approve the lines.' : 'Open the studio to continue.'}</div>
          </div>
          <Button variant="primary" onClick={() => nav(`/projects/${id}/studio`)}>
            Open in studio
          </Button>
        </div>
      ) : null}

      {data?.job?.error && (
        <div className="kt-card mb-4 flex items-start gap-3 border-danger p-4" role="alert">
          <AlertCircle className="mt-0.5 shrink-0 text-danger" aria-hidden />
          <div className="flex-1">
            <strong>Processing stopped</strong>
            <div className="text-muted">{data.job.error}</div>
            {failed && isStaff && (
              <Button size="sm" className="mt-2" onClick={() => rerun(failed.step)}>
                <RotateCcw size={14} /> Try again from "{failed.label}"
              </Button>
            )}
          </div>
        </div>
      )}

      <div className="kt-card mb-4 p-4">
        <div className="mb-2 flex items-center justify-between">
          <span>
            {running ? (cur ? `Step ${cur.index} of ${steps.length}: ${cur.label}` : 'Waiting to start') : state === 'created' ? 'Not started' : 'Idle'}
          </span>
          <span className="mono text-muted">
            {Math.round(frac * 100)}%{eta !== null && running ? `, about ${eta < 90 ? `${eta} s` : `${Math.round(eta / 60)} min`} left` : ''}
          </span>
        </div>
        <ProgressBar value={frac} label="Overall progress" />
        <div className="mt-3 flex gap-2">
          {running && isStaff && (
            <Button variant="danger" onClick={cancel}>
              Cancel
            </Button>
          )}
          {!running && isStaff && state !== 'exported' && (
            <Button onClick={() => rerun('upload')}>
              <RotateCcw size={14} /> {state === 'created' ? 'Start' : 'Run from the beginning'}
            </Button>
          )}
          <Button variant="ghost" aria-expanded={detailsOpen} aria-controls="pipeline-steps" onClick={() => setShowDetails((v) => !v)}>
            Details <ChevronDown size={14} className={detailsOpen ? 'rotate-180 transition-transform' : 'transition-transform'} aria-hidden />
          </Button>
          <Link to="/" className="kt-btn ghost no-underline">
            Back to projects
          </Link>
        </div>
      </div>

      {error && <ErrorNote error={error} retry={reload} />}
      {!data && !error && (
        <div className="space-y-2">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-10" />
          ))}
        </div>
      )}

      <ol id="pipeline-steps" hidden={!detailsOpen} className="m-0 list-none p-0" aria-label="Pipeline steps">
        {steps.map((s) => (
          <li key={s.step} className="flex items-start gap-3 border-b border-s3 py-2.5" aria-current={s.status === 'running' ? 'step' : undefined}>
            <span className="mt-0.5">
              {s.status === 'done' ? (
                <CheckCircle2 size={18} className="text-success" aria-label="done" />
              ) : s.status === 'skipped' ? (
                <CheckCircle2 size={18} className="text-success opacity-60" aria-label="done earlier" />
              ) : s.status === 'running' ? (
                <Loader2 size={18} className="animate-spin text-accent-soft" aria-label="running" />
              ) : s.status === 'failed' || s.status === 'error' ? (
                <XCircle size={18} className="text-danger" aria-label="failed" />
              ) : (
                <Circle size={18} className="text-faint" aria-label="waiting" />
              )}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className={s.status === 'pending' ? 'text-muted' : s.status === 'skipped' ? 'text-muted' : 'font-medium'}>
                  {s.index}. {s.label}
                </span>
                {s.status === 'running' && <span className="mono text-xs text-muted">{Math.round(s.progress * 100)}%</span>}
              </div>
              {s.status === 'running' && <ProgressBar value={s.progress} label={`${s.label} progress`} />}
              {s.message && <div className="mt-0.5 break-words text-xs text-muted">{s.message}</div>}
            </div>
            {isStaff && !running && s.status !== 'pending' && project?.media && (
              <Button variant="ghost" size="sm" aria-label={`Re-run from ${s.label}`} onClick={() => rerun(s.step)}>
                <RotateCcw size={13} /> Re-run from here
              </Button>
            )}
          </li>
        ))}
      </ol>
    </div>
  )
}
