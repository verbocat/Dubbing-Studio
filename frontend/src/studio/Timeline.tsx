import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Magnet, MousePointer2, Scissors, Volume2, VolumeX, ZoomIn, ZoomOut, Maximize2, LocateFixed } from 'lucide-react'
import { api } from '../lib/api'
import { useSel } from '../lib/store'
import type { Track } from '../lib/types'
import { Button } from '../components/ui'
import { tc } from '../lib/format'
import { tone } from '../lib/tone'
import { useTheme } from '../state/theme'
import { useStudio } from './store'
import { useEngine } from './ctx'
import { MergeBar, MergeButton } from './merge'
import { RULER_H, allowedWindow, buildLayout, niceStep, snapTime, type Clip } from './timelineMath'

type Peaks = { peaks: number[]; duration: number } | null
interface Drag {
  kind: 'move' | 'trim-start' | 'trim-end' | 'scrub'
  startX: number
  ids: string[]
  orig: Map<string, { start: number; end: number }>
  preview: Map<string, { start: number; end: number }>
  moved: boolean
}

const HANDLE = 6

export default function Timeline() {
  const ctl = useStudio()
  const engine = useEngine()
  const segments = useSel(ctl.store, (s) => s.segments)
  const tracks = useSel(ctl.store, (s) => s.tracks)
  const selected = useSel(ctl.store, (s) => s.selected)
  const zoom = useSel(ctl.store, (s) => s.zoom)
  const scrollT = useSel(ctl.store, (s) => s.scrollT)
  const snap = useSel(ctl.store, (s) => s.snap)
  const follow = useSel(ctl.store, (s) => s.follow)
  const tool = useSel(ctl.store, (s) => s.tool)
  const mergeOn = useSel(ctl.store, (s) => !!s.mergePick)
  const inT = useSel(ctl.store, (s) => s.inT)
  const outT = useSel(ctl.store, (s) => s.outT)
  const markers = useSel(ctl.store, (s) => s.markers)
  const duration = useSel(ctl.store, (s) => s.project?.duration ?? 0)
  const theme = useTheme()
  const layout = useMemo(() => buildLayout(segments, tracks), [segments, tracks])
  const wrap = useRef<HTMLDivElement>(null)
  const base = useRef<HTMLCanvasElement>(null)
  const over = useRef<HTMLCanvasElement>(null)
  const size = useRef({ w: 800, h: 200 })
  const [w, setW] = useState(800)
  const peaks = useRef<{ original: Peaks; background: Peaks }>({ original: null, background: null })
  const [peakVer, setPeakVer] = useState(0)
  const drag = useRef<Drag | null>(null)
  const hover = useRef<{ id: string | null; cursor: string }>({ id: null, cursor: 'default' })
  const raf = useRef({ base: 0, over: 0 })
  const colors = useRef<Record<string, string>>({})
  const hatch = useRef<CanvasPattern | null>(null)
  const snapGuide = useRef<number | null>(null)

  /* ---------------- peaks (cached by the server) ---------------- */
  useEffect(() => {
    const ac = new AbortController()
    for (const name of ['original', 'background'] as const) {
      api
        .get<{ peaks: number[]; duration: number }>(`/projects/${ctl.pid}/peaks/${name}`, { params: { buckets: 4000 }, signal: ac.signal, quiet: true })
        .then((r) => {
          peaks.current[name] = r
          setPeakVer((v) => v + 1)
        })
        .catch(() => {})
    }
    return () => ac.abort()
  }, [ctl])

  /* ---------------- coordinates ---------------- */
  const tx = (t: number) => (t - ctl.s.scrollT) * ctl.s.zoom
  const xt = (x: number) => x / ctl.s.zoom + ctl.s.scrollT

  /* ---------------- drawing ---------------- */
  const readColors = () => {
    const cs = getComputedStyle(document.documentElement)
    const g = (n: string) => cs.getPropertyValue(n).trim()
    colors.current = { s1: g('--kt-s1'), s2: g('--kt-s2'), s3: g('--kt-s3'), s4: g('--kt-s4'), s5: g('--kt-s5'), text: g('--kt-text'), muted: g('--kt-muted'), accent: g('--kt-accent'), soft: g('--kt-accent-soft'), wave: g('--kt-wave'), warn: g('--kt-warn'), success: g('--kt-success'), danger: g('--kt-danger'), playhead: g('--kt-playhead'), range: g('--kt-range'), drag: g('--kt-drag') }
  }

  const drawBase = useCallback(() => {
    raf.current.base = 0
    const cv = base.current
    if (!cv) return
    const c = cv.getContext('2d')
    if (!c) return
    if (!colors.current.s1) readColors()
    const K = colors.current
    const { w: W, h: H } = size.current
    const dpr = window.devicePixelRatio || 1
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
      cv.width = Math.round(W * dpr)
      cv.height = Math.round(H * dpr)
    }
    c.setTransform(dpr, 0, 0, dpr, 0, 0)
    c.clearRect(0, 0, W, H)
    const st = ctl.s
    const z = st.zoom
    const t0 = st.scrollT
    const t1 = t0 + W / z
    // lane backgrounds
    layout.rows.forEach((r, i) => {
      c.fillStyle = i % 2 ? K.s1 : K.s2
      c.fillRect(0, r.y, W, r.h)
    })
    // ruler
    const step = niceStep(z)
    c.fillStyle = K.s3
    c.fillRect(0, 0, W, RULER_H)
    c.font = '10px IBM Plex Mono, monospace'
    c.textBaseline = 'middle'
    const minor = step / 5
    c.strokeStyle = K.s5
    c.beginPath()
    for (let t = Math.floor(t0 / minor) * minor; t < t1; t += minor) {
      const x = Math.round((t - t0) * z) + 0.5
      c.moveTo(x, RULER_H - 5)
      c.lineTo(x, RULER_H)
    }
    c.stroke()
    c.fillStyle = K.muted
    c.beginPath()
    for (let t = Math.floor(t0 / step) * step; t < t1; t += step) {
      const x = Math.round((t - t0) * z) + 0.5
      c.moveTo(x, 8)
      c.lineTo(x, RULER_H)
      c.fillText(tc(t, step < 1), x + 3, 9)
    }
    c.strokeStyle = K.muted
    c.stroke()
    // waveforms
    for (const r of layout.rows) {
      if (r.kind !== 'wave' || !r.peak) continue
      const p = peaks.current[r.peak]
      c.fillStyle = K.muted
      c.font = '10px IBM Plex Sans, sans-serif'
      if (!p || !p.peaks.length) {
        c.fillText(`${r.label}: not ready yet`, 8, r.y + r.h / 2)
        continue
      }
      c.fillStyle = K.wave
      c.globalAlpha = r.peak === 'background' ? 0.55 : 0.9
      const mid = r.y + r.h / 2
      const n = p.peaks.length
      const per = (p.duration || duration) / n // seconds per bucket
      for (let x = 0; x < W; x++) {
        const a = Math.max(0, Math.floor((t0 + x / z) / per))
        const b = Math.min(n - 1, Math.max(a, Math.floor((t0 + (x + 1) / z) / per)))
        if (a >= n) break
        let m = 0
        for (let i = a; i <= b; i++) if (p.peaks[i] > m) m = p.peaks[i]
        const hh = Math.max(1, m * (r.h - 6))
        c.fillRect(x, mid - hh / 2, 1, hh)
      }
      c.globalAlpha = 1
      c.fillStyle = K.muted
      c.fillText(r.label, 6, r.y + 8)
    }
    // in / out range
    if (st.inT !== null || st.outT !== null) {
      const a = tx(st.inT ?? 0)
      const b = tx(st.outT ?? t1)
      c.fillStyle = K.range
      c.fillRect(Math.max(0, a), RULER_H, Math.max(0, Math.min(W, b) - Math.max(0, a)), H - RULER_H)
    }
    // clips
    if (!hatch.current) {
      const pc = document.createElement('canvas')
      pc.width = pc.height = 8
      const pg = pc.getContext('2d')!
      pg.strokeStyle = 'rgba(255,255,255,0.55)'
      pg.lineWidth = 2
      pg.beginPath()
      pg.moveTo(-2, 10)
      pg.lineTo(10, -2)
      pg.stroke()
      hatch.current = c.createPattern(pc, 'repeat')
    }
    c.font = '12px Noto Sans Devanagari, IBM Plex Sans, sans-serif'
    c.textBaseline = 'middle'
    const trackColor = new Map(tracks.map((t) => [t.id, tone(t.color)]))
    const dragIds = drag.current && drag.current.kind !== 'scrub' ? drag.current.ids : null
    for (const k of layout.clips) {
      const s = k.seg
      const x0 = tx(s.start)
      const x1 = tx(s.end)
      if (x1 < -2 || x0 > W + 2) continue
      const wpx = Math.max(2, x1 - x0)
      const col = trackColor.get(s.track_id ?? '') ?? tone(null)
      const isSel = st.selected.has(s.id)
      const dim = dragIds?.includes(s.id)
      c.globalAlpha = dim ? 0.3 : 1
      c.fillStyle = col
      c.globalAlpha *= s.kind === 'background_voice' ? 0.45 : 0.78
      roundRect(c, x0, k.y, wpx, k.h, 4)
      c.fill()
      c.globalAlpha = dim ? 0.3 : 1
      if (s.suspect_overlap && hatch.current) {
        c.fillStyle = hatch.current
        roundRect(c, x0, k.y, wpx, k.h, 4)
        c.fill()
      }
      // fit band strip
      c.fillStyle = (s.fit.band === 'green' ? K.success : s.fit.band === 'amber' ? K.warn : s.fit.band === 'red' ? K.danger : K.s5) || BAND_HEX.none
      c.fillRect(x0, k.y + k.h - 3, wpx, 3)
      if (s.audio_stale) {
        c.fillStyle = K.warn
        c.fillRect(x0 + 2, k.y + 2, 4, 4)
      }
      if (isSel) {
        c.strokeStyle = K.text
        c.lineWidth = 2
        roundRect(c, x0 + 1, k.y + 1, Math.max(0, wpx - 2), k.h - 2, 4)
        c.stroke()
        c.lineWidth = 1
      }
      if (wpx > 36) {
        c.save()
        c.beginPath()
        c.rect(x0 + 4, k.y, wpx - 8, k.h)
        c.clip()
        c.fillStyle = '#fff'
        c.fillText(s.translation || s.text, x0 + 6, k.y + k.h / 2 - 1)
        c.restore()
      }
      c.globalAlpha = 1
    }
    // markers
    c.strokeStyle = K.warn
    for (const m of st.markers) {
      const x = Math.round(tx(m)) + 0.5
      if (x < 0 || x > W) continue
      c.beginPath()
      c.moveTo(x, RULER_H)
      c.lineTo(x, H)
      c.setLineDash([3, 3])
      c.stroke()
      c.setLineDash([])
      c.fillStyle = K.warn
      c.fillRect(x - 3, RULER_H - 8, 7, 7)
    }
  }, [ctl, layout, tracks, duration])

  const drawOver = useCallback(() => {
    raf.current.over = 0
    const cv = over.current
    if (!cv) return
    const c = cv.getContext('2d')
    if (!c) return
    const { w: W, h: H } = size.current
    const dpr = window.devicePixelRatio || 1
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
      cv.width = Math.round(W * dpr)
      cv.height = Math.round(H * dpr)
    }
    c.setTransform(dpr, 0, 0, dpr, 0, 0)
    c.clearRect(0, 0, W, H)
    const K = colors.current
    const d = drag.current
    if (d && d.kind !== 'scrub') {
      const byId = new Map(layout.clips.map((k) => [k.seg.id, k]))
      for (const [id, p] of d.preview) {
        const k = byId.get(id)
        if (!k) continue
        const x0 = tx(p.start)
        const x1 = tx(p.end)
        c.fillStyle = K.drag
        c.strokeStyle = K.text
        roundRect(c, x0, k.y, Math.max(2, x1 - x0), k.h, 4)
        c.fill()
        c.stroke()
        c.fillStyle = '#fff'
        c.font = '11px IBM Plex Mono, monospace'
        c.fillText(`${tc(p.start)}`, x0 + 3, k.y - 5 < RULER_H ? k.y + 9 : k.y - 5)
      }
    }
    if (snapGuide.current !== null) {
      const x = Math.round(tx(snapGuide.current)) + 0.5
      c.strokeStyle = K.warn
      c.beginPath()
      c.moveTo(x, 0)
      c.lineTo(x, H)
      c.stroke()
    }
    if (hover.current.id && !d) {
      const k = layout.clips.find((q) => q.seg.id === hover.current.id)
      if (k) {
        c.strokeStyle = K.soft
        roundRect(c, tx(k.seg.start), k.y, Math.max(2, tx(k.seg.end) - tx(k.seg.start)), k.h, 4)
        c.stroke()
      }
    }
    // playhead
    const px = Math.round(tx(ctl.playhead.value)) + 0.5
    if (px >= -8 && px <= W + 8) {
      c.strokeStyle = K.playhead || '#e9798a'
      c.fillStyle = K.playhead || '#e9798a'
      c.beginPath()
      c.moveTo(px, 0)
      c.lineTo(px, H)
      c.stroke()
      c.beginPath()
      c.moveTo(px - 6, 0)
      c.lineTo(px + 6, 0)
      c.lineTo(px, 9)
      c.fill()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ctl, layout])

  const reqBase = useCallback(() => {
    if (!raf.current.base) raf.current.base = requestAnimationFrame(drawBase)
    reqOver()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drawBase])
  const reqOver = useCallback(() => {
    if (!raf.current.over) raf.current.over = requestAnimationFrame(drawOver)
  }, [drawOver])

  // static layer: redraw on any data / view change
  useEffect(() => {
    colors.current = {}
    hatch.current = null
    reqBase()
  }, [layout, selected, zoom, scrollT, inT, outT, markers, peakVer, w, theme, tracks, reqBase])
  // overlay layer: playhead ticks never touch React
  useEffect(() => {
    const off = ctl.playhead.subscribe((t) => {
      const st = ctl.s
      const W = size.current.w
      if (st.follow && engine.isPlaying) {
        const x = (t - st.scrollT) * st.zoom
        if (x > W * 0.9 || x < 0) ctl.set({ scrollT: Math.max(0, t - (W * 0.1) / st.zoom) })
      }
      reqOver()
    })
    reqOver()
    return () => {
      off()
      const r = raf.current
      cancelAnimationFrame(r.base)
      cancelAnimationFrame(r.over)
      // a cancelled frame must not look "already scheduled" (StrictMode re-runs effects)
      r.base = 0
      r.over = 0
    }
  }, [ctl, engine, reqOver])

  // resize
  useEffect(() => {
    const el = wrap.current
    if (!el) return
    const ro = new ResizeObserver(() => {
      const r = el.getBoundingClientRect()
      size.current = { w: Math.max(100, Math.floor(r.width)), h: Math.max(60, Math.floor(r.height)) }
      ctl.viewW = size.current.w
      setW(size.current.w)
      reqBase()
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [ctl, reqBase, layout.height])

  /* ---------------- zoom commands from the keyboard ---------------- */
  useEffect(() => {
    const fit = () => {
      const d = ctl.s.project?.duration || 1
      ctl.set({ zoom: Math.max(2, size.current.w / d), scrollT: 0 })
    }
    const sel = () => {
      const s = ctl.selectedSegs()
      if (!s.length) return fit()
      const a = Math.min(...s.map((x) => x.start))
      const b = Math.max(...s.map((x) => x.end))
      const pad = (b - a) * 0.1 + 0.2
      const z = size.current.w / (b - a + pad * 2)
      ctl.set({ zoom: Math.max(2, Math.min(800, z)), scrollT: Math.max(0, a - pad) })
    }
    ctl.bus.addEventListener('zoom-fit', fit)
    ctl.bus.addEventListener('zoom-selection', sel)
    // fit the whole project once the size is known
    const t = setTimeout(fit, 60)
    return () => {
      clearTimeout(t)
      ctl.bus.removeEventListener('zoom-fit', fit)
      ctl.bus.removeEventListener('zoom-selection', sel)
    }
  }, [ctl])

  /* ---------------- pointer interaction ---------------- */
  const pos = (e: { clientX: number; clientY: number }) => {
    const r = over.current!.getBoundingClientRect()
    return { x: e.clientX - r.left, y: e.clientY - r.top }
  }
  const hit = (x: number, y: number): { clip: Clip; zone: 'body' | 'start' | 'end' } | null => {
    // topmost last: iterate backwards so later (higher sub-lane) clips win
    for (let i = layout.clips.length - 1; i >= 0; i--) {
      const k = layout.clips[i]
      if (y < k.y || y > k.y + k.h) continue
      const x0 = tx(k.seg.start)
      const x1 = tx(k.seg.end)
      if (x < x0 - 2 || x > x1 + 2) continue
      const wpx = x1 - x0
      const zone = wpx > 24 && x - x0 <= HANDLE ? 'start' : wpx > 24 && x1 - x <= HANDLE ? 'end' : 'body'
      return { clip: k, zone }
    }
    return null
  }
  const targets = useCallback(
    (exclude: Set<string>) => {
      const a: number[] = [ctl.playhead.value, 0, duration, ...ctl.s.markers]
      for (const s of ctl.s.segments) if (!exclude.has(s.id)) a.push(s.start, s.end)
      return a
    },
    [ctl, duration],
  )

  const onDown = (e: React.PointerEvent) => {
    const { x, y } = pos(e)
    over.current!.setPointerCapture(e.pointerId)
    wrap.current?.parentElement?.parentElement?.focus({ preventScroll: true })
    if (y < RULER_H) {
      drag.current = { kind: 'scrub', startX: x, ids: [], orig: new Map(), preview: new Map(), moved: true }
      engine.seek(Math.max(0, xt(x)))
      return
    }
    const h = hit(x, y)
    if (!h) {
      if (!e.shiftKey && !e.ctrlKey && !e.metaKey) ctl.clearSelection()
      drag.current = { kind: 'scrub', startX: x, ids: [], orig: new Map(), preview: new Map(), moved: true }
      engine.seek(Math.max(0, xt(x)))
      return
    }
    const seg = h.clip.seg
    if (ctl.s.mergePick) {
      ctl.pickForMerge(seg.id)
      return
    }
    if (ctl.s.tool === 'razor') {
      void ctl.splitAt(seg.id, xt(x))
      return
    }
    if (e.shiftKey) ctl.rangeSelect(seg.id, ctl.visible())
    else if (e.ctrlKey || e.metaKey) ctl.toggleSelect(seg.id)
    else if (!ctl.s.selected.has(seg.id)) ctl.selectOnly(seg.id)
    else ctl.set({ primary: seg.id })
    if (ctl.s.tracks.find((t) => t.id === seg.track_id)?.locked) return
    const ids = h.zone === 'body' ? [...ctl.s.selected].filter((id) => ctl.seg(id)) : [seg.id]
    if (!ids.includes(seg.id)) ids.push(seg.id)
    const orig = new Map(ids.map((id) => [id, { start: ctl.seg(id)!.start, end: ctl.seg(id)!.end }]))
    drag.current = { kind: h.zone === 'start' ? 'trim-start' : h.zone === 'end' ? 'trim-end' : 'move', startX: x, ids, orig, preview: new Map(orig), moved: false }
  }

  const onMove = (e: React.PointerEvent) => {
    const { x, y } = pos(e)
    const d = drag.current
    if (!d) {
      const h = y < RULER_H ? null : hit(x, y)
      const id = h?.clip.seg.id ?? null
      const cursor = y < RULER_H ? 'col-resize' : !h ? 'default' : ctl.s.tool === 'razor' ? 'crosshair' : h.zone === 'body' ? 'grab' : 'ew-resize'
      if (id !== hover.current.id || cursor !== hover.current.cursor) {
        hover.current = { id, cursor }
        over.current!.style.cursor = cursor
        reqOver()
      }
      return
    }
    if (d.kind === 'scrub') {
      engine.seek(Math.max(0, xt(x)))
      return
    }
    if (Math.abs(x - d.startX) < 3 && !d.moved) return
    d.moved = true
    const dt = (x - d.startX) / ctl.s.zoom
    const ex = new Set(d.ids)
    const tg = ctl.s.snap ? targets(ex) : []
    const thresh = 8 / ctl.s.zoom
    snapGuide.current = null
    const prim = d.orig.get(ctl.s.primary && d.orig.has(ctl.s.primary) ? ctl.s.primary : d.ids[0])!
    let delta = dt
    if (d.kind === 'move') {
      const sn1 = snapTime(prim.start + dt, tg, thresh)
      const sn2 = snapTime(prim.end + dt, tg, thresh)
      if (sn1 !== null) {
        delta = sn1 - prim.start
        snapGuide.current = sn1
      } else if (sn2 !== null) {
        delta = sn2 - prim.end
        snapGuide.current = sn2
      }
      // clamp the whole group to every member's allowed window
      for (const id of d.ids) {
        const o = d.orig.get(id)!
        const sg = ctl.seg(id)!
        const [lo, hi] = allowedWindow(sg, ctl.s.segments.filter((q) => !ex.has(q.id)), duration)
        delta = Math.max(delta, lo - o.start)
        delta = Math.min(delta, hi - o.end)
      }
      for (const id of d.ids) {
        const o = d.orig.get(id)!
        d.preview.set(id, { start: +(o.start + delta).toFixed(3), end: +(o.end + delta).toFixed(3) })
      }
    } else {
      const id = d.ids[0]
      const o = d.orig.get(id)!
      const sg = ctl.seg(id)!
      const [lo, hi] = allowedWindow(sg, ctl.s.segments, duration)
      if (d.kind === 'trim-start') {
        let ns = o.start + dt
        const sn = snapTime(ns, tg, thresh)
        if (sn !== null) {
          ns = sn
          snapGuide.current = sn
        }
        ns = Math.max(lo, Math.min(o.end - 0.1, ns))
        d.preview.set(id, { start: +ns.toFixed(3), end: o.end })
      } else {
        let ne = o.end + dt
        const sn = snapTime(ne, tg, thresh)
        if (sn !== null) {
          ne = sn
          snapGuide.current = sn
        }
        ne = Math.min(hi, Math.max(o.start + 0.1, ne))
        d.preview.set(id, { start: o.start, end: +ne.toFixed(3) })
      }
    }
    reqOver()
  }

  const onUp = (e: React.PointerEvent) => {
    const d = drag.current
    drag.current = null
    snapGuide.current = null
    over.current?.releasePointerCapture(e.pointerId)
    if (d && d.kind !== 'scrub') {
      if (d.moved) {
        for (const [id, p] of d.preview) {
          const o = d.orig.get(id)!
          if (Math.abs(p.start - o.start) > 0.0005 || Math.abs(p.end - o.end) > 0.0005) ctl.queuePatch(id, { start: p.start, end: p.end })
        }
      }
      reqBase()
    }
    reqOver()
  }

  // wheel: Ctrl/Cmd zooms around the cursor, otherwise scrolls time (Shift or horizontal wheel)
  useEffect(() => {
    const el = over.current
    if (!el) return
    const h = (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault()
        const r = el.getBoundingClientRect()
        const x = e.clientX - r.left
        const t = x / ctl.s.zoom + ctl.s.scrollT
        const nz = Math.max(2, Math.min(800, ctl.s.zoom * Math.exp(-e.deltaY * 0.0015)))
        ctl.set({ zoom: nz, scrollT: Math.max(0, t - x / nz) })
      } else if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        e.preventDefault()
        const d = (e.deltaX || e.deltaY) / ctl.s.zoom
        ctl.set({ scrollT: Math.max(0, Math.min(Math.max(0, (ctl.s.project?.duration ?? 0) - 1), ctl.s.scrollT + d)) })
      }
    }
    el.addEventListener('wheel', h, { passive: false })
    return () => el.removeEventListener('wheel', h)
  }, [ctl])

  const setTrackFlag = async (t: Track, field: 'mute' | 'solo') => {
    try {
      await api.patch(`/projects/${ctl.pid}/tracks/${t.id}`, { [field]: !t[field] })
      await ctl.reloadTracks()
      engine.applyTracks(ctl.s.tracks)
    } catch {
      /* toast shown */
    }
  }
  const trackById = new Map(tracks.map((t) => [t.id, t]))

  return (
    <section className="flex h-[min(34vh,300px)] min-h-[180px] flex-col border-t border-s4 bg-s1" aria-label="Timeline" data-scope="timeline" tabIndex={-1}>
      <div className="flex flex-wrap items-center gap-1 border-b border-s4 px-2 py-1">
        <Button size="sm" icon aria-label="Select tool" aria-pressed={tool === 'select'} onClick={() => ctl.set({ tool: 'select' })}>
          <MousePointer2 size={14} />
        </Button>
        <Button size="sm" icon aria-label="Razor tool: click a line to split it" aria-pressed={tool === 'razor'} onClick={() => ctl.set({ tool: tool === 'razor' ? 'select' : 'razor' })}>
          <Scissors size={14} />
        </Button>
        <MergeButton icon />
        <span className="mx-1 h-4 w-px bg-s5" />
        <Button size="sm" icon aria-label="Snapping" action="view.snap" aria-pressed={snap} onClick={() => ctl.set({ snap: !snap })}>
          <Magnet size={14} />
        </Button>
        <Button size="sm" icon aria-label="Follow playhead" action="view.follow" aria-pressed={follow} onClick={() => ctl.set({ follow: !follow })}>
          <LocateFixed size={14} />
        </Button>
        <span className="mx-1 h-4 w-px bg-s5" />
        <Button size="sm" icon aria-label="Zoom out" action="view.zoom_out" onClick={() => ctl.set({ zoom: Math.max(2, zoom / 1.25) })}>
          <ZoomOut size={14} />
        </Button>
        <Button size="sm" icon aria-label="Zoom in" action="view.zoom_in" onClick={() => ctl.set({ zoom: Math.min(800, zoom * 1.25) })}>
          <ZoomIn size={14} />
        </Button>
        <Button size="sm" icon aria-label="Zoom to fit project" action="view.zoom_fit" onClick={() => ctl.bus.dispatchEvent(new CustomEvent('zoom-fit'))}>
          <Maximize2 size={14} />
        </Button>
        {mergeOn ? (
          <div className="ml-2 min-w-0 flex-1">
            <MergeBar />
          </div>
        ) : (
          <span className="ml-2 text-xs text-faint">Drag a line to move it, drag its edges to trim. Hatched lines may hide overlapping speech.</span>
        )}
      </div>
      <div className="flex min-h-0 flex-1 overflow-y-auto">
        <div className="sticky left-0 z-10 w-36 shrink-0 border-r border-s4 bg-s1" aria-label="Lanes">
          {layout.rows.map((r, i) => {
            const t = r.trackId ? trackById.get(r.trackId) : undefined
            return (
              <div key={i} className="flex items-center gap-1 border-b border-s3 px-2 text-xs" style={{ height: r.h }}>
                {r.kind === 'track' && <span className="size-2 shrink-0 rounded-full" style={{ background: tone(r.color) }} aria-hidden />}
                <span className="min-w-0 flex-1 truncate" title={r.label}>
                  {r.kind === 'ruler' ? '' : r.label}
                </span>
                {t && (
                  <>
                    <button className="kt-btn ghost icon sm" aria-label={`${t.mute ? 'Unmute' : 'Mute'} ${t.name}`} aria-pressed={t.mute} onClick={() => setTrackFlag(t, 'mute')} title="Mute lane (Alt+M)">
                      {t.mute ? <VolumeX size={12} /> : <Volume2 size={12} />}
                    </button>
                    <button className="kt-btn ghost icon sm" aria-label={`${t.solo ? 'Unsolo' : 'Solo'} ${t.name}`} aria-pressed={t.solo} onClick={() => setTrackFlag(t, 'solo')} title="Solo lane (Alt+S)">
                      S
                    </button>
                  </>
                )}
              </div>
            )
          })}
        </div>
        <div ref={wrap} className="relative min-w-0 flex-1" style={{ height: layout.height }}>
          <canvas ref={base} className="absolute inset-0 h-full w-full" aria-hidden />
          <canvas
            ref={over}
            className="absolute inset-0 h-full w-full touch-none"
            role="img"
            aria-label={`Timeline with ${segments.length} lines. Use the keyboard shortcuts to move the playhead and edit.`}
            onPointerDown={onDown}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={onUp}
            onPointerLeave={() => {
              if (!drag.current && hover.current.id) {
                hover.current = { id: null, cursor: 'default' }
                reqOver()
              }
            }}
          />
        </div>
      </div>
    </section>
  )
}

const BAND_HEX: Record<string, string> = { none: '#3d3d42' }

function roundRect(c: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const rr = Math.min(r, w / 2, h / 2)
  c.beginPath()
  c.moveTo(x + rr, y)
  c.arcTo(x + w, y, x + w, y + h, rr)
  c.arcTo(x + w, y + h, x, y + h, rr)
  c.arcTo(x, y + h, x, y, rr)
  c.arcTo(x, y, x + w, y, rr)
  c.closePath()
}
