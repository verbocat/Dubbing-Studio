import { memo, useEffect, useMemo, useRef } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { AlertTriangle, Lock, MessageSquareWarning, RefreshCw, Search, Split } from 'lucide-react'
import { useSel } from '../lib/store'
import type { Segment } from '../lib/types'
import { FitMeter } from '../components/ui'
import { tc } from '../lib/format'
import { tone } from '../lib/tone'
import { NO_FILTERS, filterSegments, useStudio } from './store'
import { useEngine } from './ctx'
import { MergeBar, MergeButton } from './merge'
import { LineStatusBadge, barMs } from './lineStatus'
import { useAiOnly, useDubLang } from './bits'

const ROW_H = 112

interface RowProps {
  seg: Segment
  color: string
  selected: boolean
  active: boolean
  onPick: (e: React.MouseEvent, s: Segment) => void
  top: number
  aiOnly: boolean
}

const Row = memo(function Row({ seg, color, selected, active, onPick, top, aiOnly }: RowProps) {
  const dubLang = useDubLang()
  const warn = seg.suspect_overlap || seg.fit.band === 'red'
  return (
    <div
      role="option"
      aria-selected={selected}
      data-seg={seg.id}
      onClick={(e) => onPick(e, seg)}
      className={`absolute left-0 right-0 cursor-pointer overflow-hidden border-b border-s3 px-3 py-2 ${selected ? 'bg-s4' : active ? 'bg-s3' : 'hover:bg-s2'}`}
      style={{ top, height: ROW_H, borderLeft: `3px solid ${selected ? 'var(--kt-accent)' : active ? 'var(--kt-accent-soft)' : 'transparent'}` }}
    >
      <div className="mb-1 flex items-center gap-2 whitespace-nowrap text-xs">
        <span className="inline-flex max-w-[96px] shrink-0 items-center gap-1 rounded-full bg-s3 px-2 py-0.5 font-medium" style={{ border: `1px solid ${color}` }}>
          <span className="size-2 shrink-0 rounded-full" style={{ background: color }} aria-hidden />
          <span className="truncate">{seg.speaker || 'Unknown'}</span>
        </span>
        <span className="mono shrink-0 text-muted">
          {tc(seg.start)} - {tc(seg.end)}
        </span>
        <span className="ml-auto flex min-w-0 shrink items-center justify-end gap-1.5 overflow-hidden">
          {seg.locked && <Lock size={12} className="text-faint" aria-label="Locked" />}
          {seg.audio_stale && !seg.activity && <RefreshCw size={12} className="text-warn" aria-label="Audio is out of date" />}
          {seg.changed_since_approval && <span className="kt-badge warn">changed</span>}
          {seg.suspect_overlap && <Split size={12} className="text-warn" aria-label="Possible overlapping speech" />}
          {seg.status === 'changes_requested' && <MessageSquareWarning size={12} className="text-danger" aria-label="Changes requested" />}
          {warn && <AlertTriangle size={12} className="text-danger" aria-label="Warning" />}
          <LineStatusBadge seg={seg} aiOnly={aiOnly} />
        </span>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <p className="m-0 line-clamp-2 text-[13px] text-muted">{seg.text || <i className="text-faint">no source text</i>}</p>
        <p lang={dubLang} dir="auto" className="deva m-0 line-clamp-2 text-[13px]">
          {seg.translation || <i className="text-faint">not translated yet</i>}
        </p>
      </div>
      <div className="mt-1.5 flex items-center gap-2">
        <FitMeter band={seg.fit.band} est={barMs(seg)} slot={seg.fit.slot_ms} />
        <span className="mono w-24 shrink-0 text-right text-[11px] text-faint">
          {(barMs(seg) / 1000).toFixed(1)} / {(seg.fit.slot_ms / 1000).toFixed(1)} s
        </span>
      </div>
    </div>
  )
})

export default function SegmentList() {
  const ctl = useStudio()
  const engine = useEngine()
  const segments = useSel(ctl.store, (s) => s.segments)
  const filters = useSel(ctl.store, (s) => s.filters)
  const selected = useSel(ctl.store, (s) => s.selected)
  const primary = useSel(ctl.store, (s) => s.primary)
  const activeId = useSel(ctl.store, (s) => s.activeId)
  const speakers = useSel(ctl.store, (s) => s.speakers)
  const follow = useSel(ctl.store, (s) => s.follow)
  const aiOnly = useAiOnly()
  const visible = useMemo(() => filterSegments(segments, filters), [segments, filters])
  const colors = useMemo(() => new Map(speakers.map((s) => [s.id, tone(s.color)])), [speakers])
  const parent = useRef<HTMLDivElement>(null)
  const virt = useVirtualizer({ count: visible.length, getScrollElement: () => parent.current, estimateSize: () => ROW_H, overscan: 6 })

  const idxOf = useMemo(() => new Map(visible.map((s, i) => [s.id, i])), [visible])
  useEffect(() => {
    const i = primary ? idxOf.get(primary) : undefined
    if (i !== undefined) virt.scrollToIndex(i, { align: 'auto' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [primary])
  useEffect(() => {
    if (follow && engine.isPlaying && activeId) {
      const i = idxOf.get(activeId)
      if (i !== undefined) virt.scrollToIndex(i, { align: 'auto' })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId])

  const pick = useRef((e: React.MouseEvent, s: Segment) => {
    if (e.shiftKey) ctl.rangeSelect(s.id, ctl.visible())
    else if (e.ctrlKey || e.metaKey) ctl.toggleSelect(s.id)
    else {
      ctl.selectOnly(s.id)
      engine.seek(s.start)
    }
    parent.current?.focus({ preventScroll: true })
  }).current

  const setF = (p: Partial<typeof filters>) => ctl.set({ filters: { ...filters, ...p } })
  const active = filters !== NO_FILTERS && JSON.stringify(filters) !== JSON.stringify(NO_FILTERS)
  const flagged = useMemo(() => segments.filter((s) => s.status === 'needs_review' || s.status === 'changes_requested' || s.suspect_overlap || s.changed_since_approval).length, [segments])
  const stale = useMemo(() => segments.filter((s) => s.audio_stale).length, [segments])

  return (
    <section className="flex min-h-0 flex-col border-r border-s4 bg-s1" aria-label="Lines" data-scope="list">
      <div className="space-y-2 border-b border-s4 p-2">
        <div className="relative">
          <Search size={14} className="absolute left-2.5 top-2 text-faint" aria-hidden />
          <input className="kt-input !min-h-[30px] pl-8" dir="auto" placeholder="Search lines" aria-label="Search lines" value={filters.q} onChange={(e) => setF({ q: e.target.value })} />
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <button className="kt-btn sm" aria-pressed={filters.needsReview} onClick={() => setF({ needsReview: !filters.needsReview })}>
            Needs review {flagged > 0 && <span className="mono">{flagged}</span>}
          </button>
          <button className="kt-btn sm" aria-pressed={filters.stale} onClick={() => setF({ stale: !filters.stale })}>
            Stale audio {stale > 0 && <span className="mono">{stale}</span>}
          </button>
          <MergeButton />
          <button className="kt-btn sm" aria-pressed={filters.fit === 'redamber'} onClick={() => setF({ fit: filters.fit === 'redamber' ? '' : 'redamber' })} title="Lines whose voice does not fit the slot (amber or red)">
            Red / amber fit
          </button>
          <select className="kt-select !min-h-[26px] !w-auto !py-0 text-xs" aria-label="Filter by speaker" value={filters.speakerId} onChange={(e) => setF({ speakerId: e.target.value })}>
            <option value="">All speakers</option>
            {speakers.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          <select className="kt-select !min-h-[26px] !w-auto !py-0 text-xs" aria-label="Filter by status" value={filters.status} onChange={(e) => setF({ status: e.target.value })}>
            <option value="">Any status</option>
            {['draft', 'translated', 'in_review', 'needs_review', 'changes_requested', 'approved', 'audio_rendered'].map((s) => (
              <option key={s} value={s}>
                {s.replace(/_/g, ' ')}
              </option>
            ))}
          </select>
          {active && (
            <button className="kt-btn ghost sm" onClick={() => ctl.set({ filters: NO_FILTERS })}>
              Clear
            </button>
          )}
        </div>
        <MergeBar />
        <div className="text-xs text-faint" aria-live="polite">
          {visible.length} of {segments.length} lines{selected.size > 1 ? `, ${selected.size} selected` : ''}
        </div>
      </div>
      <div ref={parent} role="listbox" aria-multiselectable aria-label="Segment list" tabIndex={0} className="relative min-h-0 flex-1 overflow-auto outline-offset-[-2px]">
        {visible.length === 0 ? (
          <div className="p-6 text-center text-muted">{segments.length ? 'No lines match these filters.' : 'This project has no lines yet. Run the pipeline first.'}</div>
        ) : (
          <div style={{ height: virt.getTotalSize(), position: 'relative' }}>
            {virt.getVirtualItems().map((v) => {
              const s = visible[v.index]
              return <Row key={s.id} seg={s} top={v.start} color={colors.get(s.speaker_id ?? '') ?? tone(null)} selected={selected.has(s.id)} active={activeId === s.id} onPick={pick} aiOnly={aiOnly} />
            })}
          </div>
        )}
      </div>
    </section>
  )
}
