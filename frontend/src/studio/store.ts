import { createContext, useContext } from 'react'
import { api, isAbort, ApiError } from '../lib/api'
import { Store, Ticker } from '../lib/store'
import { deletePending, listPending, putPending } from '../lib/idb'
import { toast, promptText, confirm } from '../state/ui'
import { tc } from '../lib/format'
import type { Page, Project, Segment, Speaker, Track } from '../lib/types'

export type Monitor = 'original' | 'dub' | 'mix'
export type InspectorTab = 'segment' | 'script' | 'delivery' | 'speakers' | 'qc' | 'mixer'
export type SaveStatus = 'idle' | 'saving' | 'saved' | 'offline' | 'error'

export interface Filters {
  q: string
  needsReview: boolean
  stale: boolean
  speakerId: string
  status: string
  fit: '' | 'redamber' | 'red'
}
export const NO_FILTERS: Filters = { q: '', needsReview: false, stale: false, speakerId: '', status: '', fit: '' }

export interface Conflict {
  segId: string
  mine: Record<string, unknown>
  theirs: Segment
}

export interface StudioState {
  project: Project | null
  segments: Segment[]
  speakers: Speaker[]
  tracks: Track[]
  loaded: boolean
  selected: ReadonlySet<string>
  primary: string | null
  activeId: string | null
  filters: Filters
  monitor: Monitor
  snap: boolean
  follow: boolean
  tool: 'select' | 'razor'
  zoom: number // px per second
  scrollT: number
  inT: number | null
  outT: number | null
  markers: number[]
  tab: InspectorTab
  save: { status: SaveStatus; pending: number }
  conflict: Conflict | null
  jobsRunning: number
  /** the step the running job is on (from live events), '' when none */
  jobStep: string
  findOpen: 'find' | 'replace' | null
  canUndo: boolean
  canRedo: boolean
  focusReq: { what: 'text' | 'tags' | 'comment' | 'request'; n: number } | null
  loop: boolean
  /** "Merge lines" mode: waiting for the user to click two lines (`first` is set after the first click) */
  mergePick: { first: string | null } | null
}

export const initialState = (): StudioState => ({
  project: null,
  segments: [],
  speakers: [],
  tracks: [],
  loaded: false,
  selected: new Set(),
  primary: null,
  activeId: null,
  filters: NO_FILTERS,
  monitor: 'original',
  snap: true,
  follow: true,
  tool: 'select',
  zoom: 60,
  scrollT: 0,
  inT: null,
  outT: null,
  markers: [],
  tab: 'segment',
  save: { status: 'idle', pending: 0 },
  conflict: null,
  jobsRunning: 0,
  jobStep: '',
  findOpen: null,
  canUndo: false,
  canRedo: false,
  focusReq: null,
  loop: false,
  mergePick: null,
})

export type PatchFields = Partial<Pick<Segment, 'translation' | 'start' | 'end' | 'speaker_id' | 'track_id' | 'kind' | 'speed' | 'gain_db' | 'fx' | 'voice_override_id' | 'delivery' | 'cut_off_ms'>>
const PATCH_KEYS: (keyof PatchFields)[] = ['translation', 'start', 'end', 'speaker_id', 'track_id', 'kind', 'speed', 'gain_db', 'fx', 'voice_override_id', 'delivery', 'cut_off_ms']
const MIN_LEN = 0.1
const FAR_APART_S = 5

/** The line's audio before an edit. If the edit is undone and that audio is still the line's take, it is used again (free). */
interface AudioWas {
  id: string | null
  stale: boolean
}
interface EditItem {
  segId: string
  before: PatchFields
  after: PatchFields
  audio?: AudioWas
}
/** One line's take before and after a voice generation (or a take switch). `after` is read when first undone. */
interface TakeItem {
  segId: string
  before: string | null
  beforeStale: boolean
  after?: string | null
}
interface HistoryEntry {
  segId: string
  before: PatchFields
  after: PatchFields
  ts: number
  audio?: AudioWas
  /** a split or a merge: undoing a split merges the two lines again, undoing a merge splits them where they met */
  op?: { kind: 'split' | 'merge'; at: number; /** the earlier line's end before a join, put back when the join is undone */ firstEnd?: number }
  /** one change to many lines at once (batch tweaks, replace all, apply a voice to many lines) */
  items?: EditItem[]
  /** new audio from the voice service (paid), or a take switch */
  takes?: TakeItem[]
  label?: string
}

/** Edits after which the server marks a line's audio out of date (see AUDIO_INVALIDATING in the backend). */
const AUDIO_KEYS: (keyof PatchFields)[] = ['translation', 'voice_override_id', 'speed', 'delivery', 'start', 'end', 'kind', 'speaker_id']
/** Which line fields a batch action changes, so it can be undone. */
const BULK_KEYS: Record<string, (keyof PatchFields)[]> = {
  gain: ['gain_db'],
  fx: ['fx'],
  acting: ['delivery'],
  delivery: ['delivery'],
  voice: ['voice_override_id'],
  track: ['track_id'],
  kind: ['kind'],
}
const pick = (s: Segment, keys: (keyof PatchFields)[]): PatchFields => {
  const o: PatchFields = {}
  for (const k of keys) (o as any)[k] = (s as any)[k]
  return o
}
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
const nLines = (n: number) => `${n} line${n === 1 ? '' : 's'}`

const BULK_LABEL: Record<string, string> = {
  gain: 'the volume change',
  fx: 'the voice tweaks',
  acting: 'the acting change',
  delivery: 'the delivery change',
  voice: 'the voice change',
  track: 'the track move',
  kind: 'the line kind change',
}

export const sortSegs = (a: Segment[]) => [...a].sort((x, y) => x.start - y.start || x.end - y.end)

/** Binary search: first segment index whose end > t (segments sorted by start). */
export function segmentAt(segs: Segment[], t: number): Segment | null {
  let lo = 0
  let hi = segs.length - 1
  let best = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (segs[mid].start <= t) {
      best = mid
      lo = mid + 1
    } else hi = mid - 1
  }
  // overlapping lines: walk back a few entries
  for (let i = best; i >= 0 && i > best - 8; i--) if (segs[i].end > t) return segs[i]
  return null
}

export class StudioController {
  store = new Store<StudioState>(initialState())
  playhead = new Ticker()
  pid: string
  private pending = new Map<string, PatchFields & { __regen?: boolean }>()
  private timer: ReturnType<typeof setTimeout> | undefined
  private flushing = false
  private undoStack: HistoryEntry[] = []
  private redoStack: HistoryEntry[] = []
  private retry: ReturnType<typeof setInterval> | undefined
  private onlineHandler = () => void this.flush()
  private ac = new AbortController()
  private segRefreshTimer: ReturnType<typeof setTimeout> | undefined
  clipboard: Segment[] = []
  /** one-off UI events (zoom to fit, paste into script box, refresh QC) */
  bus = new EventTarget()
  /** width in px of the timeline drawing area, reported by the timeline */
  viewW = 800

  constructor(pid: string) {
    this.pid = pid
  }

  /** Idempotent: React StrictMode runs mount, dispose, mount again on the same instance. */
  private start() {
    if (this.ac.signal.aborted) this.ac = new AbortController()
    window.removeEventListener('online', this.onlineHandler)
    window.addEventListener('online', this.onlineHandler)
    clearInterval(this.retry)
    this.retry = setInterval(() => {
      if (this.pending.size && !this.flushing) void this.flush()
    }, 10000)
  }

  dispose() {
    this.ac.abort()
    window.removeEventListener('online', this.onlineHandler)
    clearInterval(this.retry)
    clearTimeout(this.timer)
    clearTimeout(this.remixTimer)
    clearTimeout(this.segRefreshTimer)
  }

  get s() {
    return this.store.get()
  }
  set = this.store.set

  /* ------------------------------------------------ loading */
  async loadAll() {
    this.start()
    const sig = this.ac.signal
    try {
      const [project, speakers, tracks, segments] = await Promise.all([
        api.get<Project>(`/projects/${this.pid}`, { signal: sig }),
        api.get<{ items: Speaker[] }>(`/projects/${this.pid}/speakers`, { signal: sig }),
        api.get<{ items: Track[] }>(`/projects/${this.pid}/tracks`, { signal: sig }),
        this.fetchSegments(),
      ])
      this.set({ project, speakers: speakers.items, tracks: tracks.items, segments, loaded: true })
      await this.restorePending()
    } catch (e) {
      if (!isAbort(e)) this.set({ loaded: true })
    }
  }

  async fetchSegments(): Promise<Segment[]> {
    const out: Segment[] = []
    for (let page = 1; page < 50; page++) {
      const r = await api.get<Page<Segment>>(`/projects/${this.pid}/segments`, { params: { page, page_size: 5000 }, signal: this.ac.signal })
      out.push(...r.items)
      if (out.length >= r.total || !r.items.length) break
    }
    return sortSegs(out)
  }

  /** Reload lines from the server (after a job finishes), keeping local unsent edits on top. */
  refreshSegments = () => {
    clearTimeout(this.segRefreshTimer)
    this.segRefreshTimer = setTimeout(async () => {
      try {
        const segs = await this.fetchSegments()
        const merged = segs.map((x) => {
          const p = this.pending.get(x.id)
          return p ? this.applyFields(x, p) : x
        })
        this.set({ segments: merged })
        const [tracks, speakers, project] = await Promise.all([
          api.get<{ items: Track[] }>(`/projects/${this.pid}/tracks`, { signal: this.ac.signal, quiet: true }),
          api.get<{ items: Speaker[] }>(`/projects/${this.pid}/speakers`, { signal: this.ac.signal, quiet: true }),
          api.get<Project>(`/projects/${this.pid}`, { signal: this.ac.signal, quiet: true }),
        ])
        this.set({ tracks: tracks.items, speakers: speakers.items, project })
      } catch {
        /* the next event retries */
      }
    }, 300)
  }
  reloadProject = async () => {
    const project = await api.get<Project>(`/projects/${this.pid}`, { quiet: true })
    this.set({ project })
  }
  reloadTracks = async () => {
    const r = await api.get<{ items: Track[] }>(`/projects/${this.pid}/tracks`, { quiet: true })
    this.set({ tracks: r.items })
  }
  reloadSpeakers = async () => {
    const r = await api.get<{ items: Speaker[] }>(`/projects/${this.pid}/speakers`, { quiet: true })
    this.set({ speakers: r.items })
  }

  private async restorePending() {
    const rows = await listPending(this.pid)
    if (!rows.length) return
    let n = 0
    for (const r of rows) {
      const seg = this.s.segments.find((x) => x.id === r.segId)
      if (!seg) {
        void deletePending(this.pid, r.segId)
        continue
      }
      this.queuePatch(r.segId, r.fields as PatchFields, { noHistory: true })
      n++
    }
    if (n) toast.info(`Restored ${n} unsaved edit${n > 1 ? 's' : ''} from this device and saving them now.`)
  }

  /* ------------------------------------------------ segment helpers */
  seg = (id: string | null | undefined) => (id ? this.s.segments.find((x) => x.id === id) : undefined)
  get primarySeg() {
    return this.seg(this.s.primary)
  }
  selectedSegs(): Segment[] {
    const sel = this.s.selected
    return this.s.segments.filter((x) => sel.has(x.id))
  }

  replaceSegment(next: Segment) {
    this.set((s) => {
      const i = s.segments.findIndex((x) => x.id === next.id)
      const arr = s.segments.slice()
      if (i >= 0) arr[i] = next
      else arr.push(next)
      return { segments: sortSegs(arr) }
    })
  }
  replaceSegments(items: Segment[]) {
    const m = new Map(items.map((x) => [x.id, x]))
    this.set((s) => {
      const arr = s.segments.map((x) => m.get(x.id) ?? x)
      for (const it of items) if (!s.segments.some((x) => x.id === it.id)) arr.push(it)
      return { segments: sortSegs(arr) }
    })
  }
  private applyFields(seg: Segment, f: PatchFields): Segment {
    const next = { ...seg, ...f } as Segment
    if (f.translation !== undefined && f.translation !== seg.translation) next.audio_stale = true
    return next
  }

  /* ------------------------------------------------ selection */
  selectOnly(id: string | null) {
    if (id && this.s.mergePick) return this.pickForMerge(id)
    this.set({ selected: new Set(id ? [id] : []), primary: id })
  }
  toggleSelect(id: string) {
    if (this.s.mergePick) return this.pickForMerge(id)
    const sel = new Set(this.s.selected)
    if (sel.has(id)) sel.delete(id)
    else sel.add(id)
    this.set({ selected: sel, primary: sel.has(id) ? id : ([...sel].pop() ?? null) })
  }
  rangeSelect(id: string, visible: Segment[]) {
    if (this.s.mergePick) return this.pickForMerge(id)
    const a = visible.findIndex((x) => x.id === (this.s.primary ?? id))
    const b = visible.findIndex((x) => x.id === id)
    if (a < 0 || b < 0) return this.selectOnly(id)
    const [lo, hi] = a < b ? [a, b] : [b, a]
    this.set({ selected: new Set(visible.slice(lo, hi + 1).map((x) => x.id)), primary: id })
  }
  selectAll(visible: Segment[]) {
    this.set({ selected: new Set(visible.map((x) => x.id)), primary: this.s.primary ?? visible[0]?.id ?? null })
  }
  clearSelection() {
    this.set({ selected: new Set(), primary: null })
  }

  /* ------------------------------------------------ autosave pipeline */
  /** Apply an edit locally at once, then save it (debounced) with the revision check. */
  queuePatch(id: string, fields: PatchFields, o: { noHistory?: boolean; immediate?: boolean; regenerate?: boolean } = {}) {
    const seg = this.seg(id)
    if (!seg) return
    const clean: PatchFields = {}
    for (const k of PATCH_KEYS) if (k in fields) (clean as any)[k] = (fields as any)[k]
    if (clean.start !== undefined || clean.end !== undefined) {
      const st = clean.start ?? seg.start
      const en = clean.end ?? seg.end
      if (en - st < MIN_LEN || st < 0) return
    }
    if (!o.noHistory) {
      const before: PatchFields = {}
      for (const k of Object.keys(clean) as (keyof PatchFields)[]) (before as any)[k] = (seg as any)[k]
      const last = this.undoStack[this.undoStack.length - 1]
      if (last && !last.op && !last.items && !last.takes && last.segId === id && Date.now() - last.ts < 1200 && Object.keys(last.after).join() === Object.keys(clean).join()) {
        last.after = { ...last.after, ...clean }
        last.ts = Date.now()
        this.redoStack = []
        this.syncUndo()
      } else {
        this.pushHistory({ segId: id, before, after: clean, ts: Date.now(), audio: { id: seg.active_audio_id, stale: seg.audio_stale } })
      }
    }
    this.replaceSegment(this.applyFields(seg, clean))
    const prev = this.pending.get(id) ?? {}
    const merged = { ...prev, ...clean, __regen: prev.__regen || o.regenerate }
    this.pending.set(id, merged)
    void putPending({ projectId: this.pid, segId: id, fields: { ...merged }, ts: Date.now() })
    this.set({ save: { status: 'saving', pending: this.pending.size } })
    clearTimeout(this.timer)
    this.timer = setTimeout(() => void this.flush(), o.immediate ? 0 : 700)
    if ('gain_db' in clean || 'fx' in clean) this.scheduleRemix()
  }

  /** After volume or voice tweaks settle, rebuild the final mix (local work, free) so Final mix and the export match what was just heard. */
  private remixTimer: ReturnType<typeof setTimeout> | undefined
  scheduleRemix = () => {
    clearTimeout(this.remixTimer)
    this.remixTimer = setTimeout(async () => {
      await this.flushNow()
      const r = await this.post<{ job_id: string }>('/remix')
      if (r) this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
    }, 2500)
  }

  flushNow = () => {
    clearTimeout(this.timer)
    return this.flush()
  }

  private async flush() {
    if (this.flushing) return
    this.flushing = true
    try {
      for (const [id, entry] of [...this.pending]) {
        const seg = this.seg(id)
        if (!seg) {
          this.pending.delete(id)
          continue
        }
        const { __regen, ...fields } = entry
        this.pending.delete(id)
        try {
          const out = await api.patch<Segment & { job_id?: string }>(`/projects/${this.pid}/segments/${id}`, { ...fields, revision: seg.revision, regenerate: __regen || undefined }, { quiet: true, signal: this.ac.signal })
          void deletePending(this.pid, id)
          const again = this.pending.get(id)
          this.replaceSegment(again ? this.applyFields(out, again) : out)
          if (out.job_id) this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
        } catch (e) {
          if (isAbort(e)) return
          const err = e as ApiError
          if (err.status === 0) {
            this.pending.set(id, { ...entry, ...(this.pending.get(id) ?? {}) })
            this.set({ save: { status: 'offline', pending: this.pending.size } })
            return
          }
          if (err.code === 'revision_conflict') {
            const theirs = await api.get<Segment>(`/projects/${this.pid}/segments/${id}`, { quiet: true })
            this.set({ conflict: { segId: id, mine: fields, theirs }, save: { status: 'error', pending: this.pending.size } })
            return
          }
          toast.error(err.detail)
          void deletePending(this.pid, id)
          try {
            this.replaceSegment(await api.get<Segment>(`/projects/${this.pid}/segments/${id}`, { quiet: true }))
          } catch {
            /* keep the local copy */
          }
        }
      }
      this.set({ save: { status: this.pending.size ? 'saving' : 'saved', pending: this.pending.size } })
    } finally {
      this.flushing = false
    }
  }

  async resolveConflict(how: 'mine' | 'theirs' | { text: string }) {
    const c = this.s.conflict
    if (!c) return
    this.set({ conflict: null })
    if (how === 'theirs') {
      this.replaceSegment(c.theirs)
      void deletePending(this.pid, c.segId)
      this.set({ save: { status: 'saved', pending: this.pending.size } })
      return
    }
    const fields = how === 'mine' ? c.mine : { ...c.mine, translation: how.text }
    try {
      const out = await api.patch<Segment>(`/projects/${this.pid}/segments/${c.segId}`, { ...fields, revision: c.theirs.revision, force: true })
      this.replaceSegment(out)
      void deletePending(this.pid, c.segId)
      this.set({ save: { status: 'saved', pending: this.pending.size } })
    } catch {
      /* toast shown */
    }
  }

  /* ------------------------------------------------ undo / redo (this browser session) */
  private histBusy = false
  private syncUndo() {
    this.set({ canUndo: this.undoStack.length > 0, canRedo: this.redoStack.length > 0 })
  }
  private pushHistory(e: HistoryEntry) {
    this.undoStack.push(e)
    if (this.undoStack.length > 200) this.undoStack.shift()
    this.redoStack = []
    this.syncUndo()
  }
  undo = () => void this.step('undo')
  redo = () => void this.step('redo')
  /** One undo or redo. The entry only moves to the other stack once it really happened (and the user said yes, for audio). */
  private async step(dir: 'undo' | 'redo') {
    if (this.histBusy) return
    const from = dir === 'undo' ? this.undoStack : this.redoStack
    const e = from.pop()
    if (!e) return
    this.histBusy = true
    let ok: boolean
    try {
      if (e.op) ok = await this.runOp(e, dir)
      else if (e.takes) ok = await this.runTakes(e, dir)
      else ok = await this.runEdit(e, dir)
    } catch {
      ok = false
    } finally {
      this.histBusy = false
    }
    const to = dir === 'undo' ? this.redoStack : this.undoStack
    ;(ok ? to : from).push(e)
    this.syncUndo()
  }

  /** Field edits (one line, or a batch). Undo also puts back the audio the line had, when that take is still in use: free. */
  private async runEdit(e: HistoryEntry, dir: 'undo' | 'redo'): Promise<boolean> {
    const items: EditItem[] = e.items ?? [{ segId: e.segId, before: e.before, after: e.after, audio: e.audio }]
    for (const it of items) this.queuePatch(it.segId, dir === 'undo' ? it.before : it.after, { noHistory: true })
    if (e.items) toast.success(`${dir === 'undo' ? 'Undone' : 'Redone'}: ${e.label ?? 'batch change'} (${nLines(items.length)}).`)
    if (dir !== 'undo') return true
    const back = items.filter((it) => it.audio?.id && !it.audio.stale && AUDIO_KEYS.some((k) => k in it.before))
    if (!back.length) return true
    await this.settle()
    let n = 0
    for (const it of back) {
      const s = this.seg(it.segId)
      if (s && s.audio_stale && s.active_audio_id === it.audio!.id && (await this.activateTake(it.segId, it.audio!.id!))) n++
    }
    if (n) this.scheduleRemix()
    return true
  }

  /** New audio from the voice service. Undo / redo switch between the takes that already exist, after asking. */
  private async runTakes(e: HistoryEntry, dir: 'undo' | 'redo'): Promise<boolean> {
    const takes = e.takes!
    const busy = takes.some((t) => {
      const s = this.seg(t.segId)
      return s && (s.activity === 'voicing' || (this.s.jobsRunning > 0 && s.audio_stale && t.after === undefined))
    })
    if (busy) {
      toast.info('The new audio is still being made. Undo it once it is ready.')
      return false
    }
    for (const t of takes) {
      if (t.after !== undefined) continue
      const s = this.seg(t.segId)
      const now = s?.has_audio ? s.active_audio_id : null
      t.after = now && now !== t.before ? now : null // null: no new take was made (for example the generation failed)
    }
    const label = e.label ?? 'new audio'
    if (dir === 'undo') {
      const can = takes.filter((t) => t.before && t.after)
      if (!can.length) {
        await confirm({ title: 'Nothing to undo here', body: `There is no earlier take to go back to for ${label}. Nothing was changed.`, confirmLabel: 'OK' })
        return true
      }
      const none = takes.length - can.length
      const ok = await confirm({
        title: `Undo ${label}?`,
        body:
          `${nLines(can.length)} go${can.length === 1 ? 'es' : ''} back to the audio take ${can.length === 1 ? 'it' : 'they'} had before. ` +
          'The new take is kept, so Redo brings it back. No new audio is generated and nothing is charged.' +
          (none ? ` ${nLines(none)} had no earlier take and keep${none === 1 ? 's' : ''} the current audio.` : ''),
        confirmLabel: 'Undo audio',
      })
      if (!ok) return false
      await this.settle()
      let n = 0
      for (const t of can) if (await this.activateTake(t.segId, t.before!, t.beforeStale)) n++
      if (n) {
        this.scheduleRemix()
        toast.success(`Earlier audio is back on ${nLines(n)}.`)
      }
      return n > 0
    }
    const can = takes.filter((t) => t.after)
    const missing = takes.filter((t) => !t.after)
    if (missing.length && !can.length) {
      const ok = await confirm({
        title: `Generate ${nLines(missing.length)} again?`,
        body: 'There is no newer take saved to bring back, so redo means making the audio again with the voice service. This costs money.',
        confirmLabel: 'Generate again (paid)',
      })
      if (!ok) return false
      await this.regenerate(missing.map((t) => t.segId), false)
      return true
    }
    const ok = await confirm({
      title: `Redo ${label}?`,
      body:
        `${nLines(can.length)} switch${can.length === 1 ? 'es' : ''} back to the newer audio take. No new audio is generated and nothing is charged.` +
        (missing.length ? ` ${nLines(missing.length)} had no newer take and stay${missing.length === 1 ? 's' : ''} as ${missing.length === 1 ? 'it is' : 'they are'}.` : ''),
      confirmLabel: 'Redo audio',
    })
    if (!ok) return false
    await this.settle()
    let n = 0
    for (const t of can) if (await this.activateTake(t.segId, t.after!)) n++
    if (n) {
      this.scheduleRemix()
      toast.success(`Newer audio is back on ${nLines(n)}.`)
    }
    return n > 0
  }

  /** Wait until every queued edit has reached the server (at most about 5 s). */
  private async settle() {
    for (let i = 0; i < 50 && (this.flushing || this.pending.size); i++) {
      await this.flushNow()
      if (this.flushing || this.pending.size) await new Promise((r) => setTimeout(r, 100))
    }
  }

  /** Make an existing take the line's audio. Free: nothing is generated. */
  private async activateTake(segId: string, audioId: string, stale = false): Promise<boolean> {
    try {
      const out = await api.post<Segment>(`/projects/${this.pid}/segments/${segId}/takes/${audioId}/activate`, stale ? { stale: true } : {}, { signal: this.ac.signal })
      this.replaceSegment(out)
      return true
    } catch {
      return false
    }
  }

  /** The user picked another take of a line (Takes list). Undoable. */
  async switchTake(segId: string, audioId: string): Promise<boolean> {
    await this.settle()
    const s = this.seg(segId)
    if (!s) return false
    const was = { id: s.active_audio_id, stale: s.audio_stale }
    if (!(await this.activateTake(segId, audioId))) return false
    this.pushHistory({ segId, before: {}, after: {}, ts: Date.now(), takes: [{ segId, before: was.id, beforeStale: was.stale, after: audioId }], label: 'the take switch' })
    this.scheduleRemix()
    return true
  }

  /** Undo or redo a split / merge on the server. */
  private async runOp(e: HistoryEntry, dir: 'undo' | 'redo'): Promise<boolean> {
    const op = e.op!
    const doSplit = (op.kind === 'split') !== (dir === 'undo') // undoing a split is a merge, undoing a merge is a split
    const msg = dir === 'undo' ? (op.kind === 'split' ? 'Split undone: the lines are one again.' : 'Merge undone: the line is split again.') : (op.kind === 'split' ? 'Line split again.' : 'Lines merged again.')
    const ok = doSplit ? await this.splitAt(e.segId, op.at, false, msg) : await this.mergeNext(e.segId, false, msg)
    if (ok && doSplit && dir === 'undo' && op.firstEnd !== undefined) {
      // a join of far-apart lines is undone by a split at the later line's start; the earlier line must end where it used to
      this.queuePatch(e.segId, { end: op.firstEnd } as PatchFields, { noHistory: true, immediate: true })
    }
    return ok
  }

  /** Mark lines as getting new audio right away, before the server's job list says so. */
  private markVoicing(ids: string[]) {
    const set = new Set(ids)
    this.set((s) => ({ segments: s.segments.map((x) => (set.has(x.id) ? { ...x, activity: 'voicing' as const, audio_stale: true } : x)) }))
  }
  private takesOf(ids: string[]): TakeItem[] {
    return ids.flatMap((id) => {
      const s = this.seg(id)
      return s ? [{ segId: id, before: s.has_audio ? s.active_audio_id : null, beforeStale: s.audio_stale }] : []
    })
  }

  /** Several lines changed in one go (for example Replace all). One undo step. */
  patchMany(changes: { id: string; fields: PatchFields }[], label: string) {
    const items: EditItem[] = []
    for (const c of changes) {
      const s = this.seg(c.id)
      if (!s) continue
      items.push({ segId: c.id, before: pick(s, Object.keys(c.fields) as (keyof PatchFields)[]), after: c.fields, audio: { id: s.active_audio_id, stale: s.audio_stale } })
      this.queuePatch(c.id, c.fields, { noHistory: true })
    }
    if (items.length) this.pushHistory({ segId: items[0].segId, before: {}, after: {}, ts: Date.now(), items, label })
  }

  /** A batch action on the server (POST /segments/bulk) that can be undone. Values before are kept, values after are read back. */
  async bulk<T extends { count: number; job_id?: string | null }>(target: { ids?: string[]; speaker_id?: string }, action: string, value?: unknown, label?: string, o: { join?: boolean } = {}): Promise<T | null> {
    await this.settle()
    const hit = this.s.segments.filter((s) => (target.speaker_id ? s.speaker_id === target.speaker_id : !!target.ids?.includes(s.id)))
    const takes = action === 'regenerate' ? this.takesOf(hit.filter((s) => s.translation.trim()).map((s) => s.id)) : []
    const r = await this.post<T>('/segments/bulk', { ...target, action, value })
    if (!r) return null
    if (action === 'regenerate') {
      if (r.job_id) this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
      this.markVoicing(takes.map((t) => t.segId))
      if (takes.length) this.pushHistory({ segId: takes[0].segId, before: {}, after: {}, ts: Date.now(), takes, label: label ?? `the new audio for ${nLines(takes.length)}` })
      return r
    }
    const keys = BULK_KEYS[action]
    if (!keys || !hit.length) return r
    try {
      const fresh = await this.fetchSegments()
      const byId = new Map(fresh.map((x) => [x.id, x]))
      const items: EditItem[] = []
      for (const old of hit) {
        const now = byId.get(old.id)
        if (!now) continue
        const before = pick(old, keys)
        const after = pick(now, keys)
        if (!same(before, after)) items.push({ segId: old.id, before, after, audio: { id: old.active_audio_id, stale: old.audio_stale } })
      }
      this.replaceSegments(fresh.filter((x) => hit.some((h) => h.id === x.id)))
      const last = this.undoStack[this.undoStack.length - 1]
      if (items.length && o.join && last?.items && last.label === label && Date.now() - last.ts < 10000) last.items.push(...items) // one Apply button, one undo step
      else if (items.length) this.pushHistory({ segId: items[0].segId, before: {}, after: {}, ts: Date.now(), items, label: label ?? BULK_LABEL[action] ?? 'batch change' })
    } catch {
      /* the change is saved; only its undo step is missing */
    }
    return r
  }

  /** Replace a line's text from the Script tab, optionally making new audio. Both steps can be undone. */
  async applyScript(id: string, text: string, regenerate: boolean): Promise<boolean> {
    await this.settle()
    const seg = this.seg(id)
    if (!seg) return false
    const r = await api.post<Segment & { job_id?: string }>(`/projects/${this.pid}/segments/${id}/script/apply`, { text, revision: seg.revision, regenerate }).catch(() => null)
    if (!r) return false
    this.replaceSegment(r)
    if (r.translation !== seg.translation) {
      this.pushHistory({ segId: id, before: { translation: seg.translation }, after: { translation: r.translation }, ts: Date.now(), audio: { id: seg.active_audio_id, stale: seg.audio_stale } })
    }
    if (regenerate) {
      this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
      this.pushHistory({ segId: id, before: {}, after: {}, ts: Date.now(), takes: [{ segId: id, before: r.has_audio ? r.active_audio_id : null, beforeStale: true }], label: 'the new audio' })
      this.markVoicing([id])
    }
    return true
  }

  /* ------------------------------------------------ structural actions (immediate, server-confirmed) */
  async post<T>(path: string, body: unknown = {}): Promise<T | null> {
    try {
      return await api.post<T>(`/projects/${this.pid}${path}`, body, { signal: this.ac.signal })
    } catch (e) {
      if (!isAbort(e)) this.refreshSegments()
      return null
    }
  }

  /** `record` false is used by undo / redo themselves, so they do not add history of their own. */
  async splitAt(id: string, at: number, record = true, msg = 'Line split.'): Promise<boolean> {
    await this.flushNow()
    const r = await this.post<{ items: Segment[] }>(`/segments/${id}/split`, { at })
    if (!r) return false
    this.replaceSegments(r.items)
    this.selectOnly(r.items[1]?.id ?? id)
    if (record) {
      this.undoStack.push({ segId: id, before: {}, after: {}, ts: Date.now(), op: { kind: 'split', at } })
      this.redoStack = []
      this.syncUndo()
    }
    toast.success(msg)
    return true
  }
  async mergeNext(id: string, record = true, msg = 'Lines merged.'): Promise<boolean> {
    await this.flushNow()
    const first = this.seg(id)
    const later = first && sortSegs(this.s.segments).find((x) => x.id !== id && x.speaker_id === first.speaker_id && x.kind === first.kind && x.start >= first.start)
    const r = await this.post<Segment>(`/segments/${id}/merge`)
    if (!r) return false
    this.refreshSegments()
    this.selectOnly(r.id)
    if (record && later) {
      this.undoStack.push({ segId: id, before: {}, after: {}, ts: Date.now(), op: { kind: 'merge', at: later.start } })
      this.redoStack = []
      this.syncUndo()
    }
    toast.success(msg)
    return true
  }
  /* ------------------------------------------------ merge two chosen lines */
  startMerge() {
    this.set({ mergePick: { first: null }, tool: 'select' })
  }
  cancelMerge() {
    if (this.s.mergePick) this.set({ mergePick: null })
  }
  pickForMerge(id: string) {
    const m = this.s.mergePick
    if (!m) return
    if (!m.first) return this.set({ mergePick: { first: id }, selected: new Set([id]), primary: id })
    if (m.first === id) return void toast.info('That is the first line. Click a different line to join with it.')
    this.set({ mergePick: null, selected: new Set([m.first, id]), primary: id })
    void this.mergePair(m.first, id)
  }
  /** Join two lines the user chose. Different speakers are refused; lines far apart need a yes. */
  async mergePair(aId: string, bId: string): Promise<boolean> {
    await this.flushNow()
    const a = this.seg(aId)
    const b = this.seg(bId)
    if (!a || !b) return false
    if (a.speaker_id !== b.speaker_id) {
      await confirm({
        title: 'These lines cannot be joined',
        body: `${a.speaker || 'Unknown'} and ${b.speaker || 'Unknown'} are two different speakers, and two different voices cannot become one line. Pick two lines from the same speaker.`,
        confirmLabel: 'OK',
      })
      return false
    }
    if (a.kind !== b.kind) {
      await confirm({ title: 'These lines cannot be joined', body: 'One is a spoken line and the other is a sound. Pick two spoken lines.', confirmLabel: 'OK' })
      return false
    }
    const [x, y] = a.start <= b.start ? [a, b] : [b, a]
    const gap = y.start - x.end
    let force = false
    if (gap > FAR_APART_S) {
      const ok = await confirm({
        title: 'These lines are far apart',
        body: `There are ${gap.toFixed(1)} seconds between them. The joined line will run from ${tc(x.start)} to ${tc(Math.max(x.end, y.end))}. Join them anyway?`,
        confirmLabel: 'Join anyway',
      })
      if (!ok) return false
      force = true
    }
    const r = await this.post<Segment>('/segments/merge-pair', { first: x.id, second: y.id, force })
    if (!r) return false
    this.refreshSegments()
    this.set({ selected: new Set([r.id]), primary: r.id })
    this.undoStack.push({ segId: r.id, before: {}, after: {}, ts: Date.now(), op: { kind: 'merge', at: y.start, firstEnd: x.end } })
    this.redoStack = []
    this.syncUndo()
    toast.success('Lines joined. Press Regenerate to make one voice for the joined line.')
    return true
  }
  async deleteSelected() {
    const segs = this.selectedSegs()
    if (!segs.length) return
    if (!(await confirm({ title: `Delete ${segs.length} line${segs.length > 1 ? 's' : ''}?`, body: 'The lines and their audio are removed. Other lines do not move.', confirmLabel: 'Delete', danger: true }))) return
    for (const s of segs) {
      try {
        await api.del(`/projects/${this.pid}/segments/${s.id}`)
      } catch {
        break
      }
    }
    this.set((st) => ({ segments: st.segments.filter((x) => !st.selected.has(x.id)), selected: new Set(), primary: null }))
    this.refreshSegments()
  }
  async duplicate(id: string) {
    const s = this.seg(id)
    if (!s) return
    const dur = s.end - s.start
    const r = await this.post<Segment>(`/segments`, { speaker_id: s.speaker_id, start: s.end + 0.1, end: s.end + 0.1 + dur, text: s.text, translation: s.translation, kind: s.kind, track_id: s.track_id })
    if (r) {
      this.replaceSegment(r)
      this.selectOnly(r.id)
    }
  }
  async approve(id: string): Promise<boolean> {
    await this.flushNow()
    const r = await this.post<Segment>(`/segments/${id}/approve`)
    if (r) this.replaceSegment(r)
    return !!r
  }
  async requestChanges(id: string, body: string) {
    const r = await this.post<Segment>(`/segments/${id}/request-changes`, { body })
    if (r) this.replaceSegment(r)
  }
  /** New audio from the voice service (paid). `record` false is used by redo itself. */
  async regenerate(ids: string[], record = true) {
    await this.settle()
    const done: string[] = []
    const takes = this.takesOf(ids)
    for (const id of ids) {
      const r = await this.post<{ job_id: string }>(`/segments/${id}/regenerate`)
      if (r) {
        this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
        done.push(id)
      }
    }
    this.markVoicing(done)
    const t = takes.filter((x) => done.includes(x.segId))
    if (record && t.length) this.pushHistory({ segId: t[0].segId, before: {}, after: {}, ts: Date.now(), takes: t, label: t.length === 1 ? 'the new audio' : `the new audio for ${nLines(t.length)}` })
    if (done.length) toast.info('Generating voice. It will appear here when ready.')
  }
  /** Give a speaker a voice for all their lines (the suggested one when voiceId is not given); with regenerate their lines are
   * voiced again in one job (paid). One undo step brings the old audio back. */
  async applySpeakerVoice(speakerId: string, o: { voiceId?: string; regenerate: boolean }): Promise<{ count: number; job_id: string | null } | null> {
    await this.settle()
    const ids = o.regenerate ? this.s.segments.filter((x) => x.speaker_id === speakerId && x.translation.trim() && x.kind !== 'effort_non_speech').map((x) => x.id) : []
    const takes = this.takesOf(ids)
    const r = await this.post<{ count: number; job_id: string | null }>(`/speakers/${speakerId}/apply-voice`, { voice_id: o.voiceId, regenerate: o.regenerate })
    if (!r) return null
    if (r.job_id) {
      this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
      this.markVoicing(ids)
      if (takes.length) this.pushHistory({ segId: takes[0].segId, before: {}, after: {}, ts: Date.now(), takes, label: `the new audio for ${nLines(takes.length)}` })
    }
    await this.reloadSpeakers()
    this.refreshSegments()
    return r
  }
  /** Regenerate every line whose audio is out of date (Batch dialog). */
  async regenerateStale(): Promise<number | null> {
    await this.settle()
    const ids = this.s.segments.filter((x) => x.audio_stale && x.translation.trim() && x.kind !== 'effort_non_speech').map((x) => x.id)
    const takes = this.takesOf(ids)
    const r = await this.post<{ count: number; job_id: string | null }>('/regenerate-stale')
    if (!r) return null
    if (r.job_id) this.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
    this.markVoicing(ids)
    if (takes.length) this.pushHistory({ segId: takes[0].segId, before: {}, after: {}, ts: Date.now(), takes, label: `the new audio for ${nLines(takes.length)}` })
    return r.count
  }
  async lockToggle(id: string) {
    const r = await this.post<{ locked: boolean }>(`/segments/${id}/pin`, {})
    const s = this.seg(id)
    if (r && s) this.replaceSegment({ ...s, locked: r.locked })
  }
  async addMarker(t: number) {
    const body = await promptText({ title: 'Add marker', confirmLabel: 'Add', input: { label: 'Note (optional)', placeholder: 'What happens here?' } })
    if (body === null) return
    this.set((s) => ({ markers: [...s.markers, t].sort((a, b) => a - b) }))
    await this.post(`/comments`, { body: body || `Marker at ${t.toFixed(2)} s`, kind: 'marker', at: t, segment_id: this.segmentAtTime(t)?.id })
  }
  segmentAtTime = (t: number) => segmentAt(this.s.segments, t)

  /* ------------------------------------------------ view */
  setZoom(pxPerSec: number, anchorT?: number, anchorX?: number) {
    const z = Math.max(2, Math.min(800, pxPerSec))
    const s = this.s
    if (anchorT !== undefined && anchorX !== undefined) this.set({ zoom: z, scrollT: Math.max(0, anchorT - anchorX / z) })
    else this.set({ zoom: z, scrollT: s.scrollT })
  }
  /** Segments passing the current filters. */
  visible(): Segment[] {
    return filterSegments(this.s.segments, this.s.filters)
  }
}

export function filterSegments(all: Segment[], f: Filters): Segment[] {
  const q = f.q.trim().toLowerCase()
  if (!q && !f.needsReview && !f.stale && !f.speakerId && !f.status && !f.fit) return all
  return all.filter((s) => {
    if (f.needsReview && !(s.status === 'needs_review' || s.status === 'changes_requested' || s.suspect_overlap || s.changed_since_approval)) return false
    if (f.stale && !s.audio_stale) return false
    if (f.speakerId && s.speaker_id !== f.speakerId) return false
    if (f.status && s.status !== f.status) return false
    if (f.fit === 'red' && s.fit.band !== 'red') return false
    if (f.fit === 'redamber' && s.fit.band !== 'red' && s.fit.band !== 'amber') return false
    if (q && !(s.text.toLowerCase().includes(q) || s.translation.toLowerCase().includes(q))) return false
    return true
  })
}

/** A line "needs review" for the Alt+Up/Down walk: flagged, QC-suspect or stale audio. */
export const needsAttention = (s: Segment) =>
  s.status === 'needs_review' || s.status === 'changes_requested' || s.suspect_overlap || s.audio_stale || s.changed_since_approval || s.fit.band === 'red'

export const StudioCtx = createContext<StudioController | null>(null)
export function useStudio(): StudioController {
  const c = useContext(StudioCtx)
  if (!c) throw new Error('useStudio outside Studio')
  return c
}
