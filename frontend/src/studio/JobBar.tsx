import { useCallback, useEffect, useRef, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { api } from '../lib/api'
import { Button } from '../components/ui'
import { confirm, toast } from '../state/ui'
import { useStudio } from './store'

export interface ActiveJob {
  id: string
  kind: string
  status: 'queued' | 'running'
  title: string
  step: string
  message: string
  progress: number
  seconds: number
  stalled: boolean
  cancelling: boolean
}

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`

/** What keeps this project busy, in plain words, with progress and a Cancel button. Without it a click on
 *  "Apply and re-mix" while a job runs only said "already processing" and nothing showed what was going on. */
export default function JobBar() {
  const ctl = useStudio()
  const [job, setJob] = useState<ActiveJob | null>(null)
  const [busy, setBusy] = useState(false)
  const had = useRef<ActiveJob | null>(null)

  const load = useCallback(async () => {
    const r = await api.get<{ job: ActiveJob | null }>(`/projects/${ctl.pid}/jobs/active`, { quiet: true }).catch(() => undefined)
    if (r === undefined) return
    const prev = had.current
    had.current = r.job
    setJob(r.job)
    if (r.job && ctl.s.jobsRunning === 0) ctl.set({ jobsRunning: 1 })
    if (prev && !r.job) {
      // it just ended: pick up the new audio and lines
      ctl.set({ jobsRunning: 0, jobStep: '' })
      ctl.refreshSegments()
      window.dispatchEvent(new Event('studio-media-changed'))
      if (!prev.cancelling) toast.success(`Finished: ${prev.title.toLowerCase()}.`)
    }
  }, [ctl])

  useEffect(() => {
    let stop = false
    let t: ReturnType<typeof setTimeout>
    const tick = async () => {
      await load()
      if (!stop) t = setTimeout(tick, had.current ? 1500 : 5000)
    }
    void tick()
    const poke = () => {
      clearTimeout(t)
      void tick()
    }
    window.addEventListener('studio-jobs-changed', poke)
    return () => {
      stop = true
      clearTimeout(t)
      window.removeEventListener('studio-jobs-changed', poke)
    }
  }, [load])

  if (!job) return null
  const pct = Math.round(job.progress * 100)
  const cancel = async () => {
    const ok = await confirm({
      title: job.stalled ? 'Clear this stuck job?' : 'Cancel this job?',
      body: 'Nothing already saved is lost. You can start it again at any time.',
      confirmLabel: job.stalled ? 'Clear it' : 'Cancel the job',
      danger: true,
    })
    if (!ok) return
    setBusy(true)
    await api.post(`/projects/${ctl.pid}/jobs/${job.id}/cancel`).catch(() => null)
    setBusy(false)
    window.dispatchEvent(new Event('studio-jobs-changed'))
  }
  return (
    <div className="flex flex-wrap items-center gap-3 border-b border-s4 bg-s1 px-3 py-1.5 text-sm" role="status" aria-live="polite">
      <Loader2 size={14} className={job.stalled ? 'text-warn' : 'animate-spin text-accent-soft'} aria-hidden />
      <div className="min-w-0 flex-1">
        <div className="truncate">
          <strong>{job.cancelling ? 'Cancelling' : job.title}</strong>
          {job.step && !job.cancelling && <span className="text-muted">: {job.step}{job.message ? `, ${job.message}` : ''}</span>}
          <span className="ml-2 text-xs text-faint">{job.status === 'queued' ? 'waiting for a free worker' : `${mmss(job.seconds)} so far`}</span>
        </div>
        {job.stalled ? (
          <div className="text-xs text-warn">This job stopped responding (the program may have been restarted). Clear it, then start it again. Nothing is lost.</div>
        ) : (
          <div className="mt-1 h-1.5 w-full max-w-md overflow-hidden rounded bg-s3" aria-label={`${pct} percent done`}>
            <div className="h-full bg-accent transition-all" style={{ width: `${Math.max(3, pct)}%` }} />
          </div>
        )}
      </div>
      {!job.stalled && <span className="mono text-xs text-muted">{pct}%</span>}
      {!job.cancelling && (
        <Button size="sm" busy={busy} onClick={cancel}>
          {job.stalled ? 'Clear it' : 'Cancel'}
        </Button>
      )}
    </div>
  )
}
