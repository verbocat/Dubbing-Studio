import type { Segment, Track } from '../lib/types'

export const RULER_H = 24
export const WAVE_H = 44
export const SUB_H = 38

export interface Row {
  kind: 'ruler' | 'wave' | 'track'
  label: string
  y: number
  h: number
  trackId?: string
  peak?: 'original' | 'background'
  lanes?: number
  color?: string
}
export interface Clip {
  seg: Segment
  y: number
  h: number
  lane: number
}
export interface Layout {
  rows: Row[]
  clips: Clip[]
  height: number
}

/** Greedy interval packing: overlapping lines inside one track go to separate sub-lanes. */
export function packLanes(segs: Segment[]): Map<string, number> {
  const ends: number[] = []
  const out = new Map<string, number>()
  for (const s of [...segs].sort((a, b) => a.start - b.start || a.end - b.end)) {
    let lane = ends.findIndex((e) => e <= s.start + 0.001)
    if (lane < 0) {
      lane = ends.length
      ends.push(s.end)
    } else ends[lane] = s.end
    out.set(s.id, lane)
  }
  return out
}

export function buildLayout(segments: Segment[], tracks: Track[]): Layout {
  const rows: Row[] = [{ kind: 'ruler', label: '', y: 0, h: RULER_H }]
  let y = RULER_H
  rows.push({ kind: 'wave', label: 'Original audio', y, h: WAVE_H, peak: 'original' })
  y += WAVE_H
  rows.push({ kind: 'wave', label: 'Background', y, h: WAVE_H, peak: 'background' })
  y += WAVE_H
  const clips: Clip[] = []
  const byTrack = new Map<string, Segment[]>()
  for (const s of segments) {
    const k = s.track_id && tracks.some((t) => t.id === s.track_id) ? s.track_id : '_none'
    byTrack.set(k, [...(byTrack.get(k) ?? []), s])
  }
  const ordered: { id: string; name: string; color: string }[] = [...tracks].sort((a, b) => a.order - b.order).map((t) => ({ id: t.id, name: t.name, color: t.color }))
  if (byTrack.has('_none')) ordered.push({ id: '_none', name: 'No track', color: '#7a84a6' })
  for (const t of ordered) {
    const segs = byTrack.get(t.id) ?? []
    const lanes = packLanes(segs)
    const n = Math.max(1, ...[...lanes.values()].map((l) => l + 1))
    rows.push({ kind: 'track', label: t.name, y, h: n * SUB_H, trackId: t.id === '_none' ? undefined : t.id, lanes: n, color: t.color })
    for (const s of segs) clips.push({ seg: s, y: y + (lanes.get(s.id) ?? 0) * SUB_H + 3, h: SUB_H - 6, lane: lanes.get(s.id) ?? 0 })
    y += n * SUB_H
  }
  return { rows, clips, height: y }
}

/** Nearest snap target within `thresh` seconds, or null. */
export function snapTime(t: number, targets: number[], thresh: number): number | null {
  let best: number | null = null
  let bd = thresh
  for (const x of targets) {
    const d = Math.abs(x - t)
    if (d <= bd) {
      bd = d
      best = x
    }
  }
  return best
}

/** The window a line may move in without colliding with the same speaker's neighbouring lines. */
export function allowedWindow(seg: Segment, all: Segment[], duration: number): [number, number] {
  let lo = 0
  let hi = duration || Infinity
  if (seg.kind === 'dialogue' && seg.speaker_id) {
    for (const o of all) {
      if (o.id === seg.id || o.speaker_id !== seg.speaker_id || o.kind !== 'dialogue') continue
      if (o.end <= seg.start + 1e-6) lo = Math.max(lo, o.end)
      else if (o.start >= seg.end - 1e-6) hi = Math.min(hi, o.start)
    }
  }
  return [lo, hi]
}

export function niceStep(pxPerSec: number, minPx = 90): number {
  const steps = [0.04, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800]
  return steps.find((s) => s * pxPerSec >= minPx) ?? 3600
}
