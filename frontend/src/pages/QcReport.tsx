import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { FileDown } from 'lucide-react'
import { api } from '../lib/api'
import { useFetch } from '../lib/hooks'
import type { QcIssue } from '../lib/types'
import { Button, ErrorNote, Skeleton } from '../components/ui'
import { QcList } from '../components/QcList'
import { promptText, toast } from '../state/ui'
import { useAuth } from '../state/auth'

export default function QcReport() {
  const { id = '' } = useParams()
  const nav = useNavigate()
  const { isStaff } = useAuth()
  const [status, setStatus] = useState('open')
  const [sev, setSev] = useState('')
  const { data, error, reload } = useFetch<{ items: QcIssue[]; blockers: number; last_run: string | null }>(`/projects/${id}/qc`, { status })
  const items = useMemo(() => (data?.items ?? []).filter((i) => !sev || i.severity === sev), [data, sev])
  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const i of data?.items ?? []) c[i.severity] = (c[i.severity] ?? 0) + 1
    return c
  }, [data])
  const download = async (fmt: 'pdf' | 'xlsx') => {
    const r = await api.get<{ url: string }>(`/projects/${id}/qc/report.${fmt}`).catch(() => null)
    if (r) window.open(r.url, '_blank', 'noopener')
  }
  const waive = async (i: QcIssue) => {
    const reason = await promptText({ title: 'Waive this issue', body: i.message, confirmLabel: 'Waive', input: { label: 'Reason (required)', required: true } })
    if (!reason) return
    if (await api.post(`/projects/${id}/qc/${i.id}/waive`, { reason }).catch(() => null)) {
      toast.success('Waived.')
      reload()
    }
  }
  return (
    <div className="mx-auto max-w-4xl p-4 sm:p-6">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="m-0 mr-auto font-display text-2xl font-semibold">QC report</h1>
        <Link to={`/projects/${id}/studio`}>Open studio</Link>
        <Button size="sm" onClick={() => download('pdf')}>
          <FileDown size={13} /> PDF
        </Button>
        <Button size="sm" onClick={() => download('xlsx')}>
          <FileDown size={13} /> Excel
        </Button>
      </div>
      {error && <ErrorNote error={error} retry={reload} />}
      {!data && !error && <Skeleton className="h-40" />}
      {data && (
        <>
          <div className="kt-card mb-4 flex flex-wrap items-center gap-4 p-4">
            <div>
              <div className="text-xs text-muted">Blockers</div>
              <div className={`text-2xl font-semibold ${data.blockers ? 'text-danger' : 'text-success'}`}>{data.blockers}</div>
            </div>
            {['blocker', 'major', 'minor', 'info'].map((s) => (
              <div key={s}>
                <div className="text-xs text-muted">{s}</div>
                <div className="text-xl">{counts[s] ?? 0}</div>
              </div>
            ))}
            <div className="ml-auto text-sm text-muted">{data.last_run ? `Last run ${new Date(data.last_run.endsWith('Z') ? data.last_run : data.last_run + 'Z').toLocaleString()}` : 'QC has not run yet'}</div>
          </div>
          <div className="mb-3 flex gap-2">
            <select className="kt-select !w-40" aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="open">Open</option>
              <option value="waived">Waived</option>
              <option value="">All</option>
            </select>
            <select className="kt-select !w-40" aria-label="Severity" value={sev} onChange={(e) => setSev(e.target.value)}>
              <option value="">Any severity</option>
              {['blocker', 'major', 'minor', 'info'].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </div>
          <QcList items={items} onGoto={(i) => nav(`/projects/${id}/studio${i.segment_id ? `?seg=${i.segment_id}` : ''}`)} onWaive={isStaff ? waive : undefined} />
        </>
      )}
    </div>
  )
}
