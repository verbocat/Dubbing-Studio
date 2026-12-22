import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router'
import { ShieldCheck } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import type { QcIssue } from '../../lib/types'
import { Button, Skeleton } from '../../components/ui'
import { QcList } from '../../components/QcList'
import { promptText, toast } from '../../state/ui'
import { usd } from '../../lib/format'
import { useAuth } from '../../state/auth'
import { useStudio } from '../store'
import { useEngine } from '../ctx'
import { Section } from '../bits'

interface QcOut {
  items: QcIssue[]
  blockers: number
  last_run: string | null
}

export default function QcTab() {
  const ctl = useStudio()
  const engine = useEngine()
  const { isStaff } = useAuth()
  const primary = useSel(ctl.store, (s) => s.primary)
  const [all, setAll] = useState<QcOut | null>(null)
  const [mine, setMine] = useState<QcIssue[]>([])
  const [rt, setRt] = useState(false)
  const [bt, setBt] = useState(false)
  const [est, setEst] = useState<{ lines: number; roundtrip_usd: number; backtranslate_usd: number } | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    const r = await api.get<QcOut>(`/projects/${ctl.pid}/qc`, { quiet: true }).catch(() => null)
    if (r) setAll(r)
    if (primary) {
      const m = await api.get<QcOut>(`/projects/${ctl.pid}/qc`, { params: { segment_id: primary, status: '' }, quiet: true }).catch(() => null)
      setMine(m?.items ?? [])
    } else setMine([])
  }, [ctl, primary])
  useEffect(() => {
    void load()
    ctl.bus.addEventListener('qc-refresh', load)
    return () => ctl.bus.removeEventListener('qc-refresh', load)
  }, [ctl, load])
  useEffect(() => {
    if (!rt && !bt) return setEst(null)
    const ids = ctl.selectedSegs().map((s) => s.id)
    api.post<typeof est>(`/projects/${ctl.pid}/qc/estimate`, { roundtrip: rt, backtranslate: bt, segment_ids: ids.length ? ids : undefined }, { quiet: true }).then(setEst).catch(() => {})
  }, [ctl, rt, bt, primary])

  const run = async (scopeSel: boolean) => {
    setBusy(true)
    const ids = scopeSel ? ctl.selectedSegs().map((s) => s.id) : undefined
    const r = await ctl.post('/qc/run', { segment_ids: ids, roundtrip: rt, backtranslate: bt })
    setBusy(false)
    if (r) {
      toast.success('Quality check finished.')
      await load()
    }
  }
  const waive = async (i: QcIssue) => {
    const reason = await promptText({ title: 'Waive this issue', body: i.message, confirmLabel: 'Waive', input: { label: 'Reason (required)', required: true } })
    if (!reason) return
    const r = await ctl.post(`/qc/${i.id}/waive`, { reason })
    if (r) await load()
  }
  const goto = (i: QcIssue) => {
    if (i.segment_id) ctl.selectOnly(i.segment_id)
    engine.seek(i.at)
  }

  return (
    <div>
      <Section title="Run quality check">
        <div className="mb-2 flex flex-wrap gap-4">
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={rt} onChange={(e) => setRt(e.target.checked)} /> Speech round-trip
          </label>
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={bt} onChange={(e) => setBt(e.target.checked)} /> Back-translation
          </label>
        </div>
        <p className="m-0 mb-2 text-xs text-muted" aria-live="polite">
          {est ? `Estimated cost for ${est.lines} lines: ${usd(est.roundtrip_usd + est.backtranslate_usd)}.` : 'Timing, loudness and text checks are free, and listening checks on the final mix run by themselves after every mix. The two options above use paid services, so the cost is shown first.'}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" busy={busy} action="dub.run_qc" onClick={() => run(true)} disabled={ctl.s.selected.size === 0}>
            <ShieldCheck size={14} /> Run on selection
          </Button>
          <Button busy={busy} onClick={() => run(false)}>
            Run on whole project
          </Button>
        </div>
      </Section>
      <Section title={`This line (${mine.length})`}>{primary ? <QcList items={mine} onWaive={isStaff ? waive : undefined} /> : <p className="m-0 text-muted">Select a line to see its issues.</p>}</Section>
      <Section title={`Whole project (${all?.items.length ?? 0} open${all?.blockers ? `, ${all.blockers} blockers` : ''})`} aside={<Link to={`/projects/${ctl.pid}/qc`}>Full report</Link>}>
        {!all ? <Skeleton className="h-20" /> : <QcList items={all.items.slice(0, 60)} onGoto={goto} onWaive={isStaff ? waive : undefined} />}
        {all && all.items.length > 60 && <p className="text-xs text-faint">Showing the first 60. Open the full report for the rest.</p>}
      </Section>
    </div>
  )
}
