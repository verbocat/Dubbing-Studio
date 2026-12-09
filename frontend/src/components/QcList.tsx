import type { QcIssue } from '../lib/types'
import { tc } from '../lib/format'
import { Button } from './ui'

export const SEV_TONE: Record<string, string> = { blocker: 'bad', major: 'warn', minor: 'info', info: '' }

export function QcList({ items, onGoto, onWaive }: { items: QcIssue[]; onGoto?: (i: QcIssue) => void; onWaive?: (i: QcIssue) => void }) {
  if (!items.length) return <p className="m-0 text-muted">No issues.</p>
  return (
    <ul className="m-0 list-none space-y-1.5 p-0">
      {items.map((i) => (
        <li key={i.id} className={`rounded-r2 bg-s2 p-2 text-sm ${i.status === 'waived' ? 'opacity-60' : ''}`}>
          <div className="mb-0.5 flex flex-wrap items-center gap-1.5">
            <span className={`kt-badge ${SEV_TONE[i.severity]}`}>{i.severity}</span>
            <span className="text-xs text-faint">
              {i.area} / {i.check}
            </span>
            <span className="mono ml-auto text-xs text-muted">{tc(i.at)}</span>
          </div>
          <div>{i.message}</div>
          {i.fix && <div className="text-xs text-muted">Fix: {i.fix}</div>}
          {i.status === 'waived' && <div className="text-xs text-faint">Waived: {i.waive_reason}</div>}
          <div className="mt-1 flex gap-1.5">
            {onGoto && (
              <Button size="sm" variant="ghost" onClick={() => onGoto(i)}>
                Go to line
              </Button>
            )}
            {onWaive && i.status !== 'waived' && (
              <Button size="sm" variant="ghost" onClick={() => onWaive(i)}>
                Waive
              </Button>
            )}
          </div>
        </li>
      ))}
    </ul>
  )
}
