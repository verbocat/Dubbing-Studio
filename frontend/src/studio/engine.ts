import { api, isAbort } from '../lib/api'
import { BufferCache, dbToGain, getAudioContext, resumeAudio } from '../lib/audio'
import type { Fx, MediaUrls, Segment, Track } from '../lib/types'
import { toast } from '../state/ui'
import type { Monitor, StudioController } from './store'
import { segmentAt } from './store'

/** What the server needs to make the tweaked copy of a line. Always all four, so an unsaved edit is never mixed up with a saved one. */
export const fxParams = (fx?: Fx) => ({ pitch: fx?.pitch ?? 0, tempo: fx?.tempo ?? 1, bass: fx?.bass ?? 0, treble: fx?.treble ?? 0 })

interface TrackNode {
  gain: GainNode
  pan: StereoPannerNode
}

/**
 * Playback engine. The media element (video, or audio when there is no picture) is the master clock.
 * - Monitor "original": the media element's own sound.
 * - Monitor "dub": each line's audio is decoded in a window around the playhead and scheduled on the shared AudioContext.
 * - Monitor "mix": the rendered mix file, kept in sync with the clock.
 */
/** The mix file is nudged by speed up to this far apart from the video, and jumped only beyond the second limit. */
const MIX_NUDGE_S = 0.08
const MIX_RESYNC_S = 0.6
/** Playback speeds offered by the player's speed button. */
export const SPEEDS = [1, 1.25, 1.5, 2] as const

/** A dub line played through an audio element (used at speeds other than 1x, where the browser keeps the voice's pitch). */
interface ElLine {
  el: HTMLAudioElement
  node: MediaElementAudioSourceNode | null
  timer: ReturnType<typeof setTimeout> | undefined
}

/** Ask the browser to keep the pitch when playing faster (vendor names for older Safari / Firefox). */
function keepPitch(el: HTMLMediaElement) {
  const e = el as HTMLMediaElement & { preservesPitch?: boolean; mozPreservesPitch?: boolean; webkitPreservesPitch?: boolean }
  e.preservesPitch = true
  e.mozPreservesPitch = true
  e.webkitPreservesPitch = true
}

export class Engine {
  media: HTMLVideoElement | null = null
  private mixEl: HTMLAudioElement | null = null
  private previewEl: HTMLAudioElement | null = null
  urls: MediaUrls = {}
  private raf = 0
  private sched: ReturnType<typeof setInterval> | undefined
  private playing = false
  private rate = 1
  /** The chosen playback speed (speed button). Normal play runs at this rate; J / K / L shuttle starts from it. */
  private speed = 1
  private clipUrls = new Map<string, string>()
  private els = new Set<ElLine>()
  private virtualT = 0
  private virtualLast = 0
  private cache = new BufferCache(40)
  private inflight = new Map<string, Promise<AudioBuffer | null>>()
  private scheduled = new Set<string>()
  private sources = new Set<AudioBufferSourceNode>()
  private epoch = 0
  private nodes = new Map<string, TrackNode>()
  private segGain = new Map<string, GainNode>()
  private previewSrc: AudioBufferSourceNode | null = null
  private previewTok = 0
  private master: GainNode | null = null
  private loopRange: [number, number] | null = null
  private ac = new AbortController()
  private onEnded = () => this.pause()
  private lastActive: string | null = null

  constructor(private ctl: StudioController) {}

  /* ------------------------------------------------ wiring */
  attach(video: HTMLVideoElement) {
    this.media = video
    keepPitch(video)
    video.defaultPlaybackRate = this.speed // a reloaded source starts at the chosen speed too
    video.addEventListener('ended', this.onEnded)
    this.applyMonitor()
  }
  detach() {
    this.media?.removeEventListener('ended', this.onEnded)
    this.media = null
  }
  setUrls(u: MediaUrls) {
    this.urls = u
    if (this.mixEl) {
      this.mixEl.pause()
      this.mixEl.removeAttribute('src')
      this.mixEl = null
    }
  }
  dispose() {
    cancelAnimationFrame(this.raf)
    clearInterval(this.sched)
    this.stopSources()
    this.ac.abort()
    this.detach()
    if (this.mixEl) {
      this.mixEl.pause()
      this.mixEl.removeAttribute('src')
      this.mixEl.load()
    }
    if (this.previewEl) {
      this.previewEl.pause()
      this.previewEl.removeAttribute('src')
    }
    this.stopPreview()
    this.segGain.clear()
    this.cache.clear()
    this.clipUrls.forEach((u) => URL.revokeObjectURL(u))
    this.clipUrls.clear()
    try {
      this.master?.disconnect()
      this.nodes.forEach((n) => (n.gain.disconnect(), n.pan.disconnect()))
    } catch {
      /* already disconnected */
    }
    this.nodes.clear()
    this.master = null // a disconnected output node must never be reused
  }
  /** React (StrictMode / hot reload) can re-run effects on an engine that was just disposed: make it usable again. */
  revive() {
    if (this.ac.signal.aborted) this.ac = new AbortController()
  }

  get duration() {
    return this.ctl.s.project?.duration ?? this.media?.duration ?? 0
  }
  get isPlaying() {
    return this.playing
  }
  get time(): number {
    if (this.media && this.media.readyState >= 1 && this.media.src) return this.media.currentTime
    return this.virtualT
  }

  /* ------------------------------------------------ transport */
  async play() {
    if (this.playing) return
    await resumeAudio()
    this.playing = true
    const t = this.time
    if (t >= this.duration - 0.05) this.seek(0)
    this.virtualLast = performance.now()
    if (this.media?.src) {
      keepPitch(this.media)
      this.media.playbackRate = Math.max(0.25, this.rate > 0 ? this.rate : 1)
      void this.media.play().catch(() => {})
    }
    this.syncMix(true)
    this.startSched()
    cancelAnimationFrame(this.raf)
    this.raf = requestAnimationFrame(this.tick)
    this.emit()
  }
  pause() {
    if (!this.playing && this.rate === 0) return
    this.playing = false
    this.rate = this.speed
    this.media?.pause()
    this.mixEl?.pause()
    clearInterval(this.sched)
    this.stopSources()
    cancelAnimationFrame(this.raf)
    this.emit()
  }
  toggle() {
    if (this.playing) this.pause()
    else void this.play()
  }
  seek(t: number) {
    const c = Math.max(0, Math.min(this.duration || t, t))
    this.virtualT = c
    if (this.media?.src && this.media.readyState >= 1) this.media.currentTime = c
    if (this.mixEl) this.mixEl.currentTime = c
    this.stopSources()
    this.publish(c)
  }
  step(dt: number) {
    this.seek(this.time + dt)
  }
  get playbackSpeed() {
    return this.speed
  }
  /** Speed button: video, dub lines and the final mix all move to the same rate at once and stay in step. */
  setSpeed(v: number) {
    const s = SPEEDS.includes(v as (typeof SPEEDS)[number]) ? v : 1
    const wasNormal = this.rate === this.speed
    this.speed = s
    if (this.media) this.media.defaultPlaybackRate = s
    if (!this.playing) {
      this.rate = s
      return
    }
    if (!wasNormal) return // a J / K / L shuttle is running: it keeps its own rate until it stops
    this.rate = s
    if (this.media?.src) {
      keepPitch(this.media)
      this.media.playbackRate = s
    }
    this.stopSources() // lines already queued were timed for the old speed
    this.syncMix(true)
    if (this.ctl.s.monitor === 'dub') this.startSched()
  }
  /** Normal play (not a J / K / L shuttle): the dub lines are only scheduled then. */
  private get normalRate() {
    return this.rate === this.speed
  }
  /** J / K / L: repeat to speed up. */
  shuttle(dir: 1 | -1 | 0) {
    if (dir === 0) return this.pause()
    let r = this.rate
    if (!this.playing) r = 0
    if (dir > 0) r = r < 0 ? (r === -1 ? 0 : r / 2) : r === 0 ? this.speed : Math.min(8, r * 2)
    else r = r > 0 ? (r === this.speed || r === 1 ? 0 : r / 2) : r === 0 ? -1 : Math.max(-8, r * 2)
    if (r === 0) return this.pause()
    this.rate = r
    this.stopSources()
    if (!this.playing) {
      this.playing = true
      void resumeAudio()
      this.virtualLast = performance.now()
      this.raf = requestAnimationFrame(this.tick)
    }
    if (this.media?.src) {
      if (r > 0) {
        this.media.playbackRate = r
        void this.media.play().catch(() => {})
      } else this.media.pause()
    }
    this.syncMix(true)
    if (this.normalRate) this.startSched()
    else clearInterval(this.sched)
    this.emit()
  }
  loopSegment(range: [number, number] | null) {
    this.loopRange = range
    this.ctl.set({ loop: !!range })
    if (range) {
      this.seek(range[0])
      void this.play()
    }
  }
  get looping() {
    return !!this.loopRange
  }

  private emit() {
    this.listeners.forEach((f) => f(this.playing))
  }
  private listeners = new Set<(p: boolean) => void>()
  onPlayState(f: (p: boolean) => void) {
    this.listeners.add(f)
    return () => void this.listeners.delete(f)
  }

  /* ------------------------------------------------ clock */
  private tick = () => {
    if (!this.playing) return
    const now = performance.now()
    const dt = (now - this.virtualLast) / 1000
    this.virtualLast = now
    const useMedia = !!(this.media?.src && this.media.readyState >= 1)
    let t: number
    if (this.rate < 0) {
      t = Math.max(0, this.time + dt * this.rate)
      if (useMedia) this.media!.currentTime = t
      this.virtualT = t
      if (t <= 0) this.pause()
    } else if (useMedia) {
      t = this.media!.currentTime
    } else {
      this.virtualT += dt * this.rate
      t = this.virtualT
      if (this.duration && t >= this.duration) {
        t = this.duration
        this.virtualT = t
        this.pause()
      }
    }
    if (this.loopRange && t >= this.loopRange[1]) {
      this.seek(this.loopRange[0])
      t = this.loopRange[0]
    }
    this.syncMix(false)
    this.publish(t)
    this.raf = requestAnimationFrame(this.tick)
  }
  private publish(t: number) {
    this.ctl.playhead.set(t)
    const seg = segmentAt(this.ctl.s.segments, t)
    const id = seg?.id ?? null
    if (id !== this.lastActive) {
      this.lastActive = id
      this.ctl.set({ activeId: id })
    }
  }

  /* ------------------------------------------------ monitor */
  setMonitor(m: Monitor) {
    if (m === 'mix' && !this.urls.mix) {
      toast.warn('The final mix has not been rendered yet. It is made after sign-off, so you will hear the dub only for now.')
      m = 'dub'
    }
    this.ctl.set({ monitor: m })
    this.applyMonitor()
    this.stopSources()
    this.syncMix(true)
    if (this.playing && m === 'dub') this.startSched()
  }
  applyMonitor() {
    const m = this.ctl.s.monitor
    if (this.media) this.media.muted = m !== 'original'
  }
  private syncMix(force: boolean) {
    const m = this.ctl.s.monitor
    if (m !== 'mix' || !this.urls.mix) {
      this.mixEl?.pause()
      return
    }
    if (!this.mixEl) {
      this.mixEl = new Audio(this.urls.mix)
      this.mixEl.preload = 'auto'
      keepPitch(this.mixEl)
    }
    const el = this.mixEl
    const t = this.time
    const base = this.rate > 0 ? this.rate : 1
    const drift = el.currentTime - t
    if (force) {
      el.currentTime = t
      el.playbackRate = base
    } else if (!el.seeking && Math.abs(drift) > MIX_RESYNC_S) {
      // far off (a stall, a long buffer): jump once. Small gaps are never fixed by seeking, because every
      // seek stalls the element for a moment, which looks like a new gap and starts a stutter loop.
      el.currentTime = t
      el.playbackRate = base
    } else if (!el.seeking && base === this.speed && Math.abs(drift) > MIX_NUDGE_S) {
      el.playbackRate = base * (1 - Math.max(-0.05, Math.min(0.05, drift * 0.25))) // ahead: slow a little; behind: catch up
    } else {
      el.playbackRate = base
    }
    if (this.playing && this.rate > 0) void el.play().catch(() => {})
    else el.pause()
  }

  /* ------------------------------------------------ dub scheduler */
  private startSched() {
    clearInterval(this.sched)
    this.sched = setInterval(() => this.schedule(), 200)
    this.schedule()
  }
  private stopSources() {
    this.epoch++
    this.scheduled.clear()
    this.sources.forEach((s) => {
      try {
        s.stop()
      } catch {
        /* already stopped */
      }
    })
    this.sources.clear()
    this.els.forEach((l) => this.dropEl(l))
    this.els.clear()
  }
  private dropEl(l: ElLine) {
    clearTimeout(l.timer)
    l.el.pause()
    l.el.removeAttribute('src')
    try {
      l.node?.disconnect()
    } catch {
      /* already disconnected */
    }
    this.els.delete(l)
  }
  private trackNode(id: string): TrackNode {
    let n = this.nodes.get(id)
    if (!n) {
      const ctx = getAudioContext()
      if (!this.master) {
        this.master = ctx.createGain()
        this.master.connect(ctx.destination)
      }
      const gain = ctx.createGain()
      const pan = ctx.createStereoPanner()
      gain.connect(pan)
      pan.connect(this.master)
      n = { gain, pan }
      this.nodes.set(id, n)
    }
    return n
  }
  /** Apply track gain / pan / mute / solo from the mixer tab to live nodes. */
  applyTracks(tracks: Track[]) {
    const anySolo = tracks.some((t) => t.solo)
    for (const t of tracks) {
      const n = this.trackNode(t.id)
      const audible = !t.mute && (!anySolo || t.solo)
      n.gain.gain.value = audible ? dbToGain(t.gain_db) : 0
      n.pan.pan.value = t.pan
    }
  }
  private async buffer(seg: Segment): Promise<AudioBuffer | null> {
    const fp = fxParams(seg.fx)
    const key = `${seg.id}:${seg.active_audio_id}:${fp.pitch}:${fp.tempo}:${fp.bass}:${fp.treble}`
    const hit = this.cache.get(key)
    if (hit) return hit
    const run = this.inflight.get(key)
    if (run) return run
    const p = (async () => {
      try {
        const u = await api.get<{ url: string }>(`/projects/${this.ctl.pid}/segments/${seg.id}/audio-url`, { params: fp, signal: this.ac.signal, quiet: true })
        const res = await fetch(u.url, { signal: this.ac.signal })
        const ab = await res.arrayBuffer()
        this.keepClipUrl(key, new Blob([ab], { type: res.headers.get('content-type') || 'audio/wav' })) // copied before decoding empties the buffer
        const buf = await getAudioContext().decodeAudioData(ab)
        this.cache.set(key, buf)
        return buf
      } catch (e) {
        if (!isAbort(e)) console.debug('clip decode failed', seg.id)
        return null
      } finally {
        this.inflight.delete(key)
      }
    })()
    this.inflight.set(key, p)
    return p
  }
  /** A local copy of each clip for the audio-element path; at most as many as the decoded-clip cache keeps. */
  private keepClipUrl(key: string, blob: Blob) {
    const old = this.clipUrls.get(key)
    if (old) URL.revokeObjectURL(old)
    this.clipUrls.delete(key)
    this.clipUrls.set(key, URL.createObjectURL(blob))
    while (this.clipUrls.size > 40) {
      const [k, u] = this.clipUrls.entries().next().value as [string, string]
      URL.revokeObjectURL(u)
      this.clipUrls.delete(k)
    }
  }
  /**
   * Faster than 1x, a decoded clip would play higher (chipmunk voice): play the line through an audio element instead,
   * which keeps the pitch. It starts when the video clock reaches the line, at the offset the clock shows then.
   */
  private scheduleEl(seg: Segment, epoch: number) {
    const fp = fxParams(seg.fx)
    const url = this.clipUrls.get(`${seg.id}:${seg.active_audio_id}:${fp.pitch}:${fp.tempo}:${fp.bass}:${fp.treble}`)
    if (!url) return false
    const ctx = getAudioContext()
    const el = new Audio(url)
    el.preload = 'auto'
    keepPitch(el)
    const line: ElLine = { el, node: null, timer: undefined }
    try {
      line.node = ctx.createMediaElementSource(el)
      const g = ctx.createGain()
      g.gain.value = dbToGain(seg.gain_db || 0)
      line.node.connect(g)
      g.connect(this.trackNode(seg.track_id ?? '_none').gain)
      this.segGain.set(seg.id, g)
    } catch {
      return false
    }
    this.els.add(line)
    const start = () => {
      if (epoch !== this.epoch || !this.playing) return this.dropEl(line)
      const offset = Math.max(0, this.time - seg.start)
      if (isFinite(el.duration) && offset >= el.duration) return this.dropEl(line)
      el.playbackRate = this.speed
      el.currentTime = offset
      void el.play().catch(() => this.dropEl(line))
    }
    el.onended = () => this.dropEl(line)
    line.timer = setTimeout(start, Math.max(0, ((seg.start - this.time) / this.speed) * 1000))
    return true
  }
  private schedule() {
    if (!this.playing || this.ctl.s.monitor !== 'dub' || !this.normalRate) return
    const t = this.time
    const ctx = getAudioContext()
    const epoch = this.epoch
    const segs = this.ctl.s.segments
    this.applyTracks(this.ctl.s.tracks)
    for (const seg of segs) {
      if (seg.start > t + 10) break
      if (!seg.has_audio) continue
      if (seg.end + 1 < t) continue
      const key = `${seg.id}:${seg.active_audio_id}:${epoch}`
      if (this.scheduled.has(key)) continue
      if (seg.start > t + 2.5) {
        void this.buffer(seg) // prefetch only
        continue
      }
      this.scheduled.add(key)
      void this.buffer(seg).then((buf) => {
        if (!buf || epoch !== this.epoch || !this.playing) return
        if (this.speed !== 1 && this.scheduleEl(seg, epoch)) return
        const now = this.time
        const offset = Math.max(0, now - seg.start)
        if (offset >= buf.duration) return
        const src = ctx.createBufferSource()
        src.buffer = buf
        src.playbackRate.value = this.speed // only differs from 1 if the audio-element path was not possible
        const g = ctx.createGain()
        g.gain.value = dbToGain(seg.gain_db || 0)
        src.connect(g)
        g.connect(this.trackNode(seg.track_id ?? '_none').gain)
        const when = ctx.currentTime + Math.max(0, seg.start - now) / this.speed
        src.start(when, offset)
        this.sources.add(src)
        this.segGain.set(seg.id, g)
        src.onended = () => {
          this.sources.delete(src)
          if (this.segGain.get(seg.id) === g) this.segGain.delete(seg.id)
        }
      })
    }
  }

  /* ------------------------------------------------ one-off clip preview */
  async previewUrl(url: string) {
    await resumeAudio()
    if (!this.previewEl) this.previewEl = new Audio()
    this.previewEl.pause()
    this.previewEl.src = url
    this.previewEl.currentTime = 0
    await this.previewEl.play().catch(() => {})
  }
  stopPreview(cancel = true) {
    if (cancel) this.previewTok++
    this.previewEl?.pause()
    try {
      this.previewSrc?.stop()
    } catch {
      /* already stopped */
    }
    this.previewSrc = null
  }
  /** Volume while a line is already playing: heard at once, no waiting for the next play. */
  liveGain(segId: string, db: number) {
    const g = this.segGain.get(segId)
    if (g) g.gain.value = dbToGain(db)
  }
  /** Play one line exactly as it is now: its volume and its pitch / speed / tone tweaks, saved or not. */
  async previewSegment(segId: string) {
    const seg = this.ctl.seg(segId)
    if (!seg?.has_audio) return
    const tok = ++this.previewTok
    try {
      await resumeAudio()
      const buf = await this.buffer(seg)
      if (!buf || tok !== this.previewTok) return
      this.stopPreview(false)
      const ctx = getAudioContext()
      const src = ctx.createBufferSource()
      src.buffer = buf
      const g = ctx.createGain()
      g.gain.value = dbToGain(this.ctl.seg(segId)?.gain_db ?? seg.gain_db ?? 0)
      src.connect(g)
      g.connect(ctx.destination)
      src.onended = () => {
        if (this.previewSrc === src) this.previewSrc = null
      }
      this.previewSrc = src
      src.start()
    } catch {
      /* a failed fetch already showed its own message */
    }
  }
}
