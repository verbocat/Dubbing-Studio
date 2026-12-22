import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router'
import { api } from '../lib/api'
import { useProjectEvents } from '../lib/events'
import { useMedia } from '../lib/hooks'
import { useSel } from '../lib/store'
import { Skeleton, Tabs } from '../components/ui'
import { useShortcutHandlers } from '../keyboard/dispatcher'
import { toast } from '../state/ui'
import type { Take } from '../lib/types'
import { Engine } from './engine'
import { StudioController, StudioCtx, filterSegments, needsAttention, segmentAt } from './store'
import { EngineCtx } from './ctx'
import JobBar from './JobBar'
import Topbar from './Topbar'
import SegmentList from './SegmentList'
import Player from './Player'
import Timeline from './Timeline'
import Inspector from './Inspector'
import { ConflictDialog, FindReplace, OverlapDialog } from './Dialogs'

export default function Studio() {
  const { id = '' } = useParams()
  const nav = useNavigate()
  const ctl = useMemo(() => new StudioController(id), [id])
  const engine = useMemo(() => new Engine(ctl), [ctl])
  const [overlapOpen, setOverlapOpen] = useState(false)
  const narrow = useMedia('(max-width: 1000px)')
  const [pane, setPane] = useState<'list' | 'player' | 'inspector'>('list')
  const abIdx = useRef(0)
  const shownError = useRef('')

  useEffect(() => {
    engine.revive()
    void ctl.loadAll()
    return () => {
      void ctl.flushNow()
      engine.dispose()
      ctl.dispose()
    }
  }, [ctl, engine])

  // keep the unload guard honest: warn when edits are still unsent
  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => {
      if (ctl.s.save.pending > 0) e.preventDefault()
    }
    window.addEventListener('beforeunload', h)
    return () => window.removeEventListener('beforeunload', h)
  }, [ctl])

  // live job events: reload lines when a voice job finishes
  useProjectEvents(id, (e) => {
    if (e.type === 'job' && (e.data.status === 'done' || e.data.status === 'failed')) {
      ctl.set((s) => ({ jobsRunning: Math.max(0, s.jobsRunning - 1) }))
      ctl.refreshSegments()
      window.dispatchEvent(new Event('studio-media-changed'))
      ctl.set({ jobStep: '' })
    } else if (e.type === 'step') {
      if (e.data.status === 'running') ctl.set({ jobStep: String(e.data.step ?? '') })
      if (e.data.status === 'done') {
        ctl.refreshSegments()
        // the line's new audio is in the final mix now: let the player pick up the new mix without waiting for the export files
        if (e.data.step === 'mix') window.dispatchEvent(new Event('studio-media-changed'))
      }
    } else if (e.type === 'error') {
      shownError.current = String(e.data.message ?? '')
      toast.error(String(e.data.message ?? 'A background job failed.'))
      ctl.refreshSegments()
    }
  })

  // "Generating voice" must never outlive the job: a missed event, or a job that failed (for example the
  // spending limit), would leave the counter up for ever. While it is up, ask the server what is really running.
  const running = useSel(ctl.store, (s) => s.jobsRunning) > 0
  useEffect(() => {
    if (!running) return
    const ac = new AbortController()
    const t = setInterval(async () => {
      try {
        const r = await api.get<{ items: { status: string; error: string }[] }>(`/projects/${ctl.pid}/jobs`, { signal: ac.signal, quiet: true })
        if (r.items.some((j) => j.status === 'queued' || j.status === 'running')) return
        ctl.set({ jobsRunning: 0, jobStep: '' })
        ctl.refreshSegments()
        window.dispatchEvent(new Event('studio-media-changed'))
        const last = r.items[0]
        if (last?.status === 'failed' && last.error && last.error !== shownError.current) toast.error(`Voice generation stopped: ${last.error}`)
      } catch {
        /* try again on the next tick */
      }
    }, 3000)
    return () => {
      clearInterval(t)
      ac.abort()
    }
  }, [ctl, running])

  const loaded = useSel(ctl.store, (s) => s.loaded)
  const project = useSel(ctl.store, (s) => s.project)

  /* ------------------------------------------------ shortcut handlers */
  const fps = () => ctl.s.project?.fps || 25
  const selOrAt = useCallback(() => {
    const sel = ctl.selectedSegs()
    if (sel.length) return sel
    const a = segmentAt(ctl.s.segments, ctl.playhead.value)
    return a ? [a] : []
  }, [ctl])
  const boundaries = () => {
    const set = new Set<number>([0])
    for (const s of ctl.s.segments) {
      set.add(s.start)
      set.add(s.end)
    }
    return [...set].sort((a, b) => a - b)
  }
  const gotoBoundary = (dir: 1 | -1) => {
    const t = ctl.playhead.value
    const b = boundaries()
    const n = dir > 0 ? b.find((x) => x > t + 0.01) : [...b].reverse().find((x) => x < t - 0.01)
    if (n !== undefined) engine.seek(n)
  }
  const gotoWord = (dir: 1 | -1) => {
    const t = ctl.playhead.value
    const seg = segmentAt(ctl.s.segments, t) ?? ctl.primarySeg
    if (!seg) return gotoBoundary(dir)
    const n = Math.max(1, seg.translation.split(/\s+/).filter(Boolean).length)
    const pts = Array.from({ length: n + 1 }, (_, i) => seg.start + ((seg.end - seg.start) * i) / n)
    const next = dir > 0 ? pts.find((x) => x > t + 0.02) : [...pts].reverse().find((x) => x < t - 0.02)
    if (next !== undefined) engine.seek(next)
    else gotoBoundary(dir)
  }
  const nudge = (dt: number) => {
    for (const s of ctl.selectedSegs()) {
      const st = Math.max(0, +(s.start + dt).toFixed(3))
      const en = +(st + (s.end - s.start)).toFixed(3)
      if (ctl.s.project?.duration && en > ctl.s.project.duration + 0.05) continue
      ctl.queuePatch(s.id, { start: st, end: en })
    }
  }
  const walk = (dir: 1 | -1, pred: (s: import('../lib/types').Segment) => boolean) => {
    const vis = filterSegments(ctl.s.segments, ctl.s.filters)
    const i = vis.findIndex((x) => x.id === ctl.s.primary)
    const order = dir > 0 ? vis.slice(i + 1) : vis.slice(0, Math.max(0, i)).reverse()
    const n = order.find(pred)
    if (n) {
      ctl.selectOnly(n.id)
      engine.seek(n.start)
    } else toast.info(pred === needsAttention ? 'No more lines need review in that direction.' : 'No more lines.')
  }
  const zoomBy = (f: number) => {
    const t = ctl.playhead.value
    const z = ctl.s.zoom
    const nz = Math.max(2, Math.min(800, z * f))
    // keep the playhead at the same screen position
    const x = (t - ctl.s.scrollT) * z
    ctl.set({ zoom: nz, scrollT: Math.max(0, t - x / nz) })
  }
  const trackOfPrimary = () => ctl.s.tracks.find((t) => t.id === ctl.primarySeg?.track_id)
  const setTrack = async (field: 'mute' | 'solo') => {
    const t = trackOfPrimary()
    if (!t) return toast.info('Select a line first. Its lane is muted or soloed.')
    const out = await api.patch<import('../lib/types').Track>(`/projects/${id}/tracks/${t.id}`, { [field]: !t[field] }).catch(() => null)
    if (out) {
      await ctl.reloadTracks()
      engine.applyTracks(ctl.s.tracks)
    }
  }
  const abTake = async () => {
    const seg = ctl.primarySeg
    if (!seg) return
    const r = await api.get<{ items: Take[] }>(`/projects/${id}/segments/${seg.id}/takes`).catch(() => null)
    if (!r || r.items.length < 1) return toast.info('This line has no audio yet.')
    if (r.items.length < 2) return void engine.previewUrl(r.items[0].url)
    const cur = r.items.findIndex((t) => t.active)
    const prev = r.items[(cur - 1 + r.items.length) % r.items.length]
    abIdx.current = 1 - abIdx.current
    const pick = abIdx.current === 0 ? r.items[cur] : prev
    toast.info(abIdx.current === 0 ? 'Playing the current take.' : 'Playing the previous take.')
    void engine.previewUrl(pick.url)
  }

  useShortcutHandlers(
    {
      'transport.play_pause': () => engine.toggle(),
      'transport.loop_segment': () => {
        const s = ctl.primarySeg
        const st = ctl.s
        if (engine.looping) return engine.loopSegment(null)
        if (s) engine.loopSegment([s.start, s.end])
        else if (st.inT !== null && st.outT !== null && st.outT > st.inT) engine.loopSegment([st.inT, st.outT])
        else toast.info('Select a line to loop it.')
      },
      'transport.shuttle_back': () => engine.shuttle(-1),
      'transport.shuttle_pause': () => engine.shuttle(0),
      'transport.shuttle_forward': () => engine.shuttle(1),
      'transport.step_back': () => engine.step(-1 / fps()),
      'transport.step_forward': () => engine.step(1 / fps()),
      'transport.jump_back': () => engine.step(-1),
      'transport.jump_forward': () => engine.step(1),
      'transport.go_start': () => engine.seek(0),
      'transport.go_end': () => engine.seek(engine.duration),
      'transport.prev_boundary': () => gotoBoundary(-1),
      'transport.next_boundary': () => gotoBoundary(1),
      'transport.prev_word': () => gotoWord(-1),
      'transport.next_word': () => gotoWord(1),
      'list.prev': () => walk(-1, () => true),
      'list.next': () => walk(1, () => true),
      'list.extend_prev': () => {
        const vis = ctl.visible()
        const i = vis.findIndex((x) => x.id === ctl.s.primary)
        if (i > 0) ctl.set({ selected: new Set([...ctl.s.selected, vis[i - 1].id]), primary: vis[i - 1].id })
      },
      'list.extend_next': () => {
        const vis = ctl.visible()
        const i = vis.findIndex((x) => x.id === ctl.s.primary)
        if (i >= 0 && i < vis.length - 1) ctl.set({ selected: new Set([...ctl.s.selected, vis[i + 1].id]), primary: vis[i + 1].id })
      },
      'edit.select_all': () => ctl.selectAll(ctl.visible()),
      'edit.split': () => {
        const t = ctl.playhead.value
        const seg = segmentAt(ctl.s.segments, t) ?? ctl.primarySeg
        if (!seg) return toast.info('Move the playhead over a line to split it.')
        void ctl.splitAt(seg.id, t)
      },
      'edit.delete': () => void ctl.deleteSelected(),
      'edit.duplicate': () => ctl.primarySeg && void ctl.duplicate(ctl.primarySeg.id),
      'edit.copy': () => {
        ctl.clipboard = ctl.selectedSegs()
        if (ctl.clipboard.length) toast.info(`Copied ${ctl.clipboard.length} line${ctl.clipboard.length > 1 ? 's' : ''}.`)
      },
      'edit.cut': () => {
        ctl.clipboard = ctl.selectedSegs()
        void ctl.deleteSelected()
      },
      'edit.paste': async () => {
        const t0 = ctl.playhead.value
        const base = ctl.clipboard[0]?.start ?? 0
        for (const c of ctl.clipboard) {
          const r = await ctl.post<import('../lib/types').Segment>('/segments', { speaker_id: c.speaker_id, start: t0 + (c.start - base), end: t0 + (c.end - base), text: c.text, translation: c.translation, kind: c.kind, track_id: c.track_id })
          if (r) ctl.replaceSegment(r)
        }
      },
      'edit.undo': () => ctl.undo(),
      'edit.redo': () => ctl.redo(),
      'edit.nudge_left': () => nudge(-0.01),
      'edit.nudge_right': () => nudge(0.01),
      'edit.nudge_left_100': () => nudge(-0.1),
      'edit.nudge_right_100': () => nudge(0.1),
      'edit.nudge_left_frame': () => nudge(-1 / fps()),
      'edit.nudge_right_frame': () => nudge(1 / fps()),
      'edit.trim_start': () => {
        const s = ctl.primarySeg
        const t = ctl.playhead.value
        if (s && t < s.end - 0.1) ctl.queuePatch(s.id, { start: +t.toFixed(3) })
      },
      'edit.trim_end': () => {
        const s = ctl.primarySeg
        const t = ctl.playhead.value
        if (s && t > s.start + 0.1) ctl.queuePatch(s.id, { end: +t.toFixed(3) })
      },
      'edit.merge': () => ctl.primarySeg && void ctl.mergeNext(ctl.primarySeg.id),
      'marks.set_in': () => ctl.set({ inT: ctl.playhead.value }),
      'marks.set_out': () => ctl.set({ outT: ctl.playhead.value }),
      'marks.add_marker': () => void ctl.addMarker(ctl.playhead.value),
      'marks.next_marker': () => {
        const t = ctl.playhead.value
        const m = ctl.s.markers.find((x) => x > t + 0.01) ?? ctl.s.markers[0]
        if (m !== undefined) engine.seek(m)
      },
      'view.zoom_in': () => zoomBy(1.25),
      'view.zoom_out': () => zoomBy(1 / 1.25),
      'view.zoom_fit': () => ctl.bus.dispatchEvent(new CustomEvent('zoom-fit')),
      'view.zoom_selection': () => ctl.bus.dispatchEvent(new CustomEvent('zoom-selection')),
      'view.snap': () => ctl.set({ snap: !ctl.s.snap }),
      'view.follow': () => ctl.set({ follow: !ctl.s.follow }),
      'view.monitor_original': () => engine.setMonitor('original'),
      'view.monitor_dub': () => engine.setMonitor('dub'),
      'view.monitor_mix': () => engine.setMonitor('mix'),
      'tracks.mute': () => void setTrack('mute'),
      'tracks.solo': () => void setTrack('solo'),
      'dub.edit_text': () => {
        if (!ctl.s.primary) return false
        ctl.set({ tab: 'script', focusReq: { what: 'text', n: Date.now() } })
      },
      'dub.save_regen': async () => {
        const s = ctl.primarySeg
        if (s) await ctl.regenerate([s.id])
      },
      'dub.approve_next': async () => {
        const s = ctl.primarySeg
        if (!s || ctl.s.project?.mode === 'ai_only') return
        if (await ctl.approve(s.id)) walk(1, () => true)
      },
      'dub.request_changes': () => {
        if (!ctl.s.primary || ctl.s.project?.mode === 'ai_only') return
        ctl.set({ tab: 'segment', focusReq: { what: 'request', n: Date.now() } })
      },
      'dub.prev_review': () => walk(-1, needsAttention),
      'dub.next_review': () => walk(1, needsAttention),
      'dub.delivery_tab': () => ctl.set({ tab: 'delivery', focusReq: { what: 'tags', n: Date.now() } }),
      'dub.paste_target': async () => {
        try {
          const text = await navigator.clipboard.readText()
          ctl.set({ tab: 'script' })
          setTimeout(() => ctl.bus.dispatchEvent(new CustomEvent('paste-target', { detail: text })), 60)
        } catch {
          toast.warn('The browser did not allow reading the clipboard. Paste into the box in the Script tab instead.')
          ctl.set({ tab: 'script', focusReq: { what: 'text', n: Date.now() } })
        }
      },
      'dub.ab_take': () => void abTake(),
      'dub.add_overlap': () => setOverlapOpen(true),
      'dub.lock': () => ctl.primarySeg && void ctl.lockToggle(ctl.primarySeg.id),
      'dub.run_qc': async () => {
        const ids = selOrAt().map((s) => s.id)
        const r = await ctl.post('/qc/run', { segment_ids: ids })
        if (r) {
          ctl.set({ tab: 'qc' })
          ctl.bus.dispatchEvent(new CustomEvent('qc-refresh'))
          toast.success('Quality check finished.')
        }
      },
      'app.save': async () => {
        await ctl.flushNow()
        toast.success(ctl.s.save.pending ? 'Saving. Some edits are waiting for the connection.' : 'All changes are saved.')
      },
      'app.find': () => ctl.set({ findOpen: 'find' }),
      'app.replace': () => ctl.set({ findOpen: 'replace' }),
      'app.escape': () => {
        if (ctl.s.mergePick) return ctl.cancelMerge()
        if (engine.looping) engine.loopSegment(null)
        ctl.clearSelection()
      },
    },
    'editor',
  )

  if (!loaded || !project) {
    return (
      <div className="grid h-full grid-rows-[48px_1fr_220px] gap-px bg-s4" aria-busy="true" aria-label="Loading studio">
        <Skeleton className="rounded-none" />
        <div className="grid grid-cols-[360px_1fr_360px] gap-px">
          <Skeleton className="rounded-none" />
          <Skeleton className="rounded-none" />
          <Skeleton className="rounded-none" />
        </div>
        <Skeleton className="rounded-none" />
      </div>
    )
  }

  return (
    <StudioCtx.Provider value={ctl}>
      <EngineCtx.Provider value={engine}>
        <div className="flex h-full flex-col overflow-hidden bg-s0">
          <Topbar onBack={() => nav(`/`)} />
          <JobBar />
          {narrow && (
            <div className="border-b border-s4 bg-s1 px-2">
              <Tabs
                label="Studio panes"
                value={pane}
                onChange={setPane}
                tabs={[
                  { id: 'list', label: 'Lines' },
                  { id: 'player', label: 'Video' },
                  { id: 'inspector', label: 'Inspector' },
                ]}
              />
            </div>
          )}
          <div className={narrow ? 'min-h-0 flex-1' : 'grid min-h-0 flex-1 grid-cols-[minmax(300px,380px)_minmax(0,1fr)_minmax(320px,400px)] grid-rows-[minmax(0,1fr)]'}>
            {(!narrow || pane === 'list') && <SegmentList />}
            {(!narrow || pane === 'player') && <Player />}
            {(!narrow || pane === 'inspector') && <Inspector />}
          </div>
          <Timeline />
        </div>
        {overlapOpen && <OverlapDialog onClose={() => setOverlapOpen(false)} />}
        <ConflictDialog />
        <FindReplace />
      </EngineCtx.Provider>
    </StudioCtx.Provider>
  )
}
