import { Merge } from 'lucide-react'
import { useSel } from '../lib/store'
import { Button } from '../components/ui'
import { useStudio } from './store'

/** "Merge lines": click it, then click two lines. Same speaker only; lines far apart ask first. */
export function MergeButton({ icon = false }: { icon?: boolean }) {
  const ctl = useStudio()
  const on = useSel(ctl.store, (s) => !!s.mergePick)
  const toggle = () => (on ? ctl.cancelMerge() : ctl.startMerge())
  return icon ? (
    <Button size="sm" icon aria-label="Merge two lines" title="Merge two lines: click this, then click two lines" aria-pressed={on} onClick={toggle}>
      <Merge size={14} />
    </Button>
  ) : (
    <button className="kt-btn sm" aria-pressed={on} title="Click this, then click two lines of the same speaker to join them" onClick={toggle}>
      <Merge size={13} aria-hidden /> Merge lines
    </button>
  )
}

export function MergeBar() {
  const ctl = useStudio()
  const pick = useSel(ctl.store, (s) => s.mergePick)
  if (!pick) return null
  return (
    <div role="status" aria-live="polite" className="flex items-center gap-2 rounded-md border border-accent bg-s3 px-2 py-1 text-xs">
      <Merge size={13} className="shrink-0 text-accent-soft" aria-hidden />
      <span className="min-w-0 flex-1">{pick.first ? 'Now click the second line to join it with the first.' : 'Click the first line you want to join.'}</span>
      <button className="kt-btn ghost sm" onClick={() => ctl.cancelMerge()}>
        Cancel
      </button>
    </div>
  )
}
