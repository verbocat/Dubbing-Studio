import { useEffect, useRef, useState } from 'react'
import { Pause, Play, Repeat, SkipBack, SkipForward, StepBack, StepForward } from 'lucide-react'
import { api } from '../lib/api'
import { useSel } from '../lib/store'
import type { Cue, Language, MediaUrls, SubtitleTrack } from '../lib/types'
import { Button } from '../components/ui'
import { useAuth } from '../state/auth'
import { confirm, toast } from '../state/ui'
import { tc } from '../lib/format'
import { useStudio } from './store'
import { useEngine } from './ctx'
import { SPEEDS } from './engine'
import { useClockRef, useDebouncedValue, useIsPlaying, usePlayhead } from './hooks'

function Subtitle({ cues, lang }: { cues: Cue[]; lang: string }) {
  const [text, setText] = useState('')
  const last = useRef(-2)
  usePlayhead((t) => {
    let lo = 0
    let hi = cues.length - 1
    let found = -1
    while (lo <= hi) {
      const mid = (lo + hi) >> 1
      if (cues[mid].start <= t) {
        found = mid
        lo = mid + 1
      } else hi = mid - 1
    }
    const i = found >= 0 && cues[found].end > t ? found : -1
    if (i !== last.current) {
      last.current = i
      setText(i >= 0 ? cues[i].text : '')
    }
  })
  if (!text) return null
  return (
    <div lang={lang} dir="auto" className="deva pointer-events-none absolute inset-x-4 bottom-3 text-center text-lg font-semibold leading-snug text-white" style={{ textShadow: '0 1px 3px #000, 0 0 8px #000' }}>
      <span className="whitespace-pre-line rounded bg-black/55 px-2 py-0.5 box-decoration-clone">{text}</span>
    </div>
  )
}

/** A refreshed link to the same file differs only by its signature. */
const sameFile0 = (a: MediaUrls, b: MediaUrls) => {
  const key = (u: MediaUrls) => (u.video ?? u.original_audio)?.split('?')[0]
  return key(a) === key(b)
}

export default function Player() {
  const ctl = useStudio()
  const engine = useEngine()
  const video = useRef<HTMLVideoElement>(null)
  const [urls, setUrls] = useState<MediaUrls>({})
  const [cues, setCues] = useState<Cue[]>([])
  const [subLang, setSubLang] = useState<string | null>(null) // null = not chosen yet (shows the dub), '' = off
  const [tracks, setTracks] = useState<SubtitleTrack[]>([])
  const [exportDefault, setExportDefault] = useState('')
  const [allLangs, setAllLangs] = useState<Language[]>([])
  const [adding, setAdding] = useState(false)
  const [speed, setSpeed] = useState(() => engine.playbackSpeed)
  const { isStaff } = useAuth()
  const playing = useIsPlaying()
  const monitor = useSel(ctl.store, (s) => s.monitor)
  const loop = useSel(ctl.store, (s) => s.loop)
  const project = useSel(ctl.store, (s) => s.project)
  const segments = useSel(ctl.store, (s) => s.segments)
  const hasSrc = !!(urls.video ?? urls.original_audio)
  const clock = useClockRef<HTMLSpanElement>((t) => tc(t))
  const subVersion = useDebouncedValue(segments, 1500)

  // media URLs are short-lived signed links: fetch now and refresh every 10 minutes
  useEffect(() => {
    const ac = new AbortController()
    const load = async (first: boolean) => {
      try {
        const u = await api.get<MediaUrls>(`/projects/${ctl.pid}/media`, { signal: ac.signal, quiet: true })
        setUrls((old) => {
          const v = video.current
          // swapping the video link mid-playback must keep position and play state
          // a refreshed link to the SAME file differs only by its signature: while playing, keep the current one
          if (!first && v && (u.video ?? u.original_audio) && (old.video ?? old.original_audio) !== (u.video ?? u.original_audio) && !(sameFile0(old, u) && !v.paused)) {
            const t = v.currentTime
            const was = !v.paused
            v.src = (u.video ?? u.original_audio)!
            v.currentTime = t
            if (was) void v.play().catch(() => {})
          }
          if (!first && v && !v.paused && sameFile0(old, u)) return { ...u, video: old.video, original_audio: old.original_audio }
          return u
        })
        engine.setUrls(u)
      } catch {
        /* retried on the next interval */
      }
    }
    void load(true)
    const timer = setInterval(() => void load(false), 10 * 60 * 1000)
    const again = () => void load(false) // a job finished: the mix file may have changed
    window.addEventListener('studio-media-changed', again)
    return () => {
      ac.abort()
      clearInterval(timer)
      window.removeEventListener('studio-media-changed', again)
    }
  }, [ctl, engine])

  useEffect(() => {
    const v = video.current
    if (!v) return
    engine.attach(v)
    return () => engine.detach()
  }, [engine, hasSrc])

  // which subtitle languages this project has (dub, original speech, extras chosen at upload or added here)
  useEffect(() => {
    const ac = new AbortController()
    api
      .get<{ items: SubtitleTrack[]; default: string }>(`/projects/${ctl.pid}/subtitles`, { signal: ac.signal, quiet: true })
      .then((r) => {
        setTracks(r.items)
        setExportDefault(r.default)
      })
      .catch(() => {})
    return () => ac.abort()
  }, [ctl, subVersion, project?.subtitle_langs, project?.source_lang])

  // the choice is remembered per project on this computer
  useEffect(() => {
    const saved = localStorage.getItem(`subs:${ctl.pid}`)
    if (saved !== null) setSubLang(saved)
  }, [ctl.pid])
  const lang = subLang ?? project?.dub_lang ?? ''
  const pickSub = (v: string) => {
    setSubLang(v)
    localStorage.setItem(`subs:${ctl.pid}`, v)
  }

  useEffect(() => {
    if (!lang) {
      setCues([])
      return
    }
    const ac = new AbortController()
    api
      .get<{ cues: Cue[] }>(`/projects/${ctl.pid}/subtitles/${lang}`, { signal: ac.signal, quiet: true })
      .then((r) => setCues(r.cues))
      .catch(() => setCues([]))
    return () => ac.abort()
  }, [ctl, lang, subVersion])

  const startAdd = () => {
    setAdding(true)
    if (!allLangs.length)
      api
        .get<{ items: Language[] }>('/languages', { quiet: true })
        .then((r) => setAllLangs(r.items))
        .catch(() => {})
  }
  const addLanguage = async (code: string) => {
    setAdding(false)
    if (!code) return
    const name = allLangs.find((l) => l.code === code)?.name ?? code
    const ok = await confirm({
      title: `Make ${name} subtitles?`,
      body: 'The original lines are sent to the translation service. On a paid service this costs money.',
      confirmLabel: 'Make subtitles',
    })
    if (!ok) return
    try {
      const r = await api.post<{ items: SubtitleTrack[]; translated: number }>(`/projects/${ctl.pid}/subtitles/${code}/generate`, {})
      setTracks(r.items)
      pickSub(code)
      toast.success(`${name} subtitles are ready.`)
    } catch {
      /* the api layer shows the error */
    }
  }
  const toggleExportDefault = async (on: boolean) => {
    try {
      const r = await api.put<{ default: string }>(`/projects/${ctl.pid}/subtitles/default`, { lang: on ? lang : '' })
      setExportDefault(r.default)
    } catch {
      /* shown by the api layer */
    }
  }

  const src = urls.video ?? urls.original_audio
  const hasVideo = !!urls.video
  const mon = (m: 'original' | 'dub' | 'mix', label: string, key: string) => (
    <Button size="sm" aria-pressed={monitor === m} onClick={() => engine.setMonitor(m)} title={`${label} (${key})`}>
      <span className="mono text-[10px] opacity-70">{key}</span> {label}
    </Button>
  )

  return (
    <section className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-s0" aria-label="Video player">
      <div className="relative grid min-h-0 flex-1 place-items-center overflow-hidden bg-black">
        {src ? (
          <video
            ref={video}
            src={src}
            playsInline
            preload="auto"
            className={hasVideo ? 'absolute inset-0 h-full w-full object-contain' : 'hidden'}
            onClick={() => engine.toggle()}
            onLoadedMetadata={() => engine.applyMonitor()}
            onError={() => api.get<MediaUrls>(`/projects/${ctl.pid}/media`, { quiet: true }).then(setUrls).catch(() => {})}
            aria-label="Project video"
          />
        ) : (
          <div className="p-6 text-center text-muted">No media yet.</div>
        )}
        {!hasVideo && src && <div className="p-6 text-center text-muted">This project is audio only. Use the timeline to review.</div>}
        {lang && <Subtitle cues={cues} lang={lang} />}
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-1.5 border-t border-s4 bg-s1 p-2">
        <Button icon size="sm" aria-label="Go to start" action="transport.go_start" onClick={() => engine.seek(0)}>
          <SkipBack size={14} />
        </Button>
        <Button icon size="sm" aria-label="Step one frame back" action="transport.step_back" onClick={() => engine.step(-1 / (project?.fps || 25))}>
          <StepBack size={14} />
        </Button>
        <Button icon variant="primary" aria-label={playing ? 'Pause' : 'Play'} action="transport.play_pause" onClick={() => engine.toggle()}>
          {playing ? <Pause size={16} /> : <Play size={16} />}
        </Button>
        <Button icon size="sm" aria-label="Step one frame forward" action="transport.step_forward" onClick={() => engine.step(1 / (project?.fps || 25))}>
          <StepForward size={14} />
        </Button>
        <Button icon size="sm" aria-label="Go to end" action="transport.go_end" onClick={() => engine.seek(engine.duration)}>
          <SkipForward size={14} />
        </Button>
        <Button
          icon
          size="sm"
          aria-label="Loop the selected line"
          aria-pressed={loop}
          action="transport.loop_segment"
          onClick={() => {
            const s = ctl.primarySeg
            if (engine.looping) engine.loopSegment(null)
            else if (s) engine.loopSegment([s.start, s.end])
          }}
        >
          <Repeat size={14} />
        </Button>
        <label className="ml-1 flex items-center gap-1 text-xs text-muted" title="Playback speed. Video, dub and final mix all play at this speed, with the voice pitch kept.">
          Speed
          <select
            className="kt-select !min-h-[28px] !w-auto !py-0 text-xs"
            aria-label="Playback speed"
            value={speed}
            onChange={(e) => {
              const v = Number(e.target.value)
              engine.setSpeed(v)
              setSpeed(engine.playbackSpeed)
            }}
          >
            {SPEEDS.map((v) => (
              <option key={v} value={v}>
                {v === 1.25 ? '1.25' : v.toFixed(1)}x
              </option>
            ))}
          </select>
        </label>
        <span className="mono ml-1 text-sm" aria-label="Current time">
          <span ref={clock}>00:00.00</span> <span className="text-faint">/ {tc(project?.duration ?? 0)}</span>
        </span>
        <span className="flex-1" />
        <div role="group" aria-label="Monitor" className="flex gap-1">
          {mon('original', 'Original', '1')}
          {mon('dub', 'Dub only', '2')}
          {mon('mix', 'Final mix', '3')}
        </div>
        <label className="ml-2 flex items-center gap-1 text-xs text-muted">
          Subtitles
          <select
            className="kt-select !min-h-[28px] !w-auto !py-0 text-xs"
            aria-label="Subtitle language"
            value={lang}
            onChange={(e) => (e.target.value === '+add' ? startAdd() : pickSub(e.target.value))}
          >
            <option value="">Off</option>
            {tracks.map((t) => (
              <option key={t.code} value={t.code}>
                {t.name}
                {t.kind === 'dub' ? ' (dub)' : t.kind === 'source' ? ' (original)' : ''}
                {t.ready ? '' : ' (not made yet)'}
              </option>
            ))}
            {lang && !tracks.some((t) => t.code === lang) && <option value={lang}>{lang}</option>}
            {isStaff && <option value="+add">+ Add a language</option>}
          </select>
        </label>
        {adding && (
          <select autoFocus className="kt-select !min-h-[28px] !w-auto !py-0 text-xs" aria-label="Language to add" value="" onChange={(e) => void addLanguage(e.target.value)} onBlur={() => setAdding(false)}>
            <option value="">Choose a language</option>
            {allLangs
              .filter((l) => !tracks.some((t) => t.code === l.code))
              .map((l) => (
                <option key={l.code} value={l.code}>
                  {l.name}
                </option>
              ))}
          </select>
        )}
        {isStaff && lang && (
          <label className="flex items-center gap-1 text-xs text-muted" title="The exported video holds every subtitle language as a track. This one is switched on when the video starts.">
            <input type="checkbox" checked={exportDefault === lang} onChange={(e) => void toggleExportDefault(e.target.checked)} /> On in export
          </label>
        )}
      </div>
    </section>
  )
}
