import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { CheckCircle2, FileVideo, Plus, Trash2, Upload } from 'lucide-react'
import { api, isAbort } from '../lib/api'
import { uploadFile, type UploadHandle } from '../lib/upload'
import { useFetch } from '../lib/hooks'
import type { Language, Mode, Project } from '../lib/types'
import { Button, Field, MODE_LABEL, ProgressBar, Spinner } from '../components/ui'
import LanguageSearch from '../components/LanguageSearch'
import LanguagePicker from '../components/LanguagePicker'
import LanguageFlag from '../components/LanguageFlag'
import { bytes, cls } from '../lib/format'
import { toast } from '../state/ui'
import { useAuth } from '../state/auth'

export const QC_PROFILES = [
  { id: 'web', label: 'Web / social', hint: 'Loudness about -16 LUFS' },
  { id: 'netflix', label: 'Netflix-style', hint: 'Dialogue-gated, about -27 LKFS' },
  { id: 'paramount', label: 'Paramount-style', hint: 'Dialogue-gated, about -24 LKFS' },
  { id: 'ebu_r128', label: 'Broadcast (EBU R128)', hint: 'Loudness about -23 LUFS' },
]

const MODES: { id: Mode; title: string; text: string }[] = [
  { id: 'ai_only', title: 'AI only', text: 'The system transcribes, translates and speaks every line by itself. Quality checks still run, but no person reads the lines. Fastest and cheapest. Best for drafts and low-risk content.' },
  { id: 'ai_plus_linguist', title: 'AI + linguist', text: 'The AI makes a first draft, then a linguist reviews the lines that were flagged and approves them before the voice is made. A good balance for most work.' },
  { id: 'full_linguist', title: 'Full linguist', text: 'A linguist checks every single line before anything is spoken. The AI only suggests. Slowest and the most careful. Use it for premium or sensitive content.' },
]

type Phase = 'idle' | 'creating' | 'uploading' | 'finishing' | 'starting' | 'paused' | 'error'
const STEPS = ['Basics', 'Video', 'Options', 'Review']

function videoMeta(file: File): Promise<number> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file)
    const v = document.createElement('video')
    v.preload = 'metadata'
    const done = (d: number) => {
      URL.revokeObjectURL(url)
      v.removeAttribute('src')
      resolve(d)
    }
    v.onloadedmetadata = () => done(isFinite(v.duration) ? v.duration : 0)
    v.onerror = () => done(0)
    v.src = url
  })
}

export default function NewProject() {
  const nav = useNavigate()
  const { isStaff } = useAuth()
  const { data: langs } = useFetch<{ items: Language[] }>('/languages')
  const [step, setStep] = useState(0)
  const [name, setName] = useState('')
  const [src, setSrc] = useState('en')
  const [dub, setDub] = useState('hi')
  const [subs, setSubs] = useState<string[]>([])
  const [mode, setMode] = useState<Mode>('ai_plus_linguist')
  const [file, setFile] = useState<File | null>(null)
  const [duration, setDuration] = useState(0)
  const [qc, setQc] = useState('web')
  const [gloss, setGloss] = useState<{ source: string; target: string }[]>([])
  const [bulk, setBulk] = useState('')
  const [phase, setPhase] = useState<Phase>('idle')
  const [prog, setProg] = useState({ received: 0, size: 0 })
  const [msg, setMsg] = useState('')
  const handle = useRef<UploadHandle | null>(null)
  const ac = useRef<AbortController | null>(null)
  const drop = useRef<HTMLInputElement>(null)

  useEffect(() => () => ac.current?.abort(), [])
  useEffect(() => {
    if (!file) return
    let alive = true
    videoMeta(file).then((d) => alive && setDuration(d))
    return () => {
      alive = false
    }
  }, [file])

  const L: Language[] = langs?.items ?? [
    { code: 'en', name: 'English' },
    { code: 'hi', name: 'Hindi' },
  ]
  const langName = (c: string) => (c === 'auto' ? 'Detect automatically' : (L.find((l) => l.code === c)?.name ?? c))
  const subChoices = L.filter((l) => l.code !== dub && l.code !== src && !subs.includes(l.code))
  const est = useMemo(() => {
    if (!duration) return null
    const min = duration / 60
    return { cost: min * 0.35, time: Math.max(2, Math.round(min * 0.6 + 1)) }
  }, [duration])

  const valid = [name.trim().length > 0 && src !== dub, !!file, true, true]

  const run = async () => {
    if (!file) return
    ac.current?.abort()
    const c = new AbortController()
    ac.current = c
    setMsg('')
    try {
      let pid = handle.current?.projectId
      if (!pid) {
        setPhase('creating')
        const glossary = gloss.filter((g) => g.source.trim() && g.target.trim())
        const p = await api.post<Project>('/projects', { name: name.trim(), source_lang: src, dub_lang: dub, subtitle_langs: subs, mode, glossary, settings: { qc_profile: qc } }, { signal: c.signal })
        pid = p.id
        handle.current = { projectId: pid }
      }
      setPhase('uploading')
      await uploadFile(file, handle.current!, setProg, c.signal)
      setPhase('finishing')
      await api.post(`/projects/${pid}/upload/${handle.current!.assetId}/complete`, {}, { signal: c.signal })
      setPhase('starting')
      await api.post(`/projects/${pid}/jobs`, { from_step: 'upload' }, { signal: c.signal })
      toast.success('Upload complete. Processing has started.')
      nav(`/projects/${pid}`)
    } catch (e) {
      if (isAbort(e)) {
        setPhase('paused')
        setMsg('Upload paused. Resume to continue from where it stopped.')
      } else {
        setPhase('error')
        setMsg((e as Error).message)
      }
    }
  }
  const cancel = () => ac.current?.abort()
  const discard = async () => {
    const pid = handle.current?.projectId
    handle.current = null
    setPhase('idle')
    setProg({ received: 0, size: 0 })
    if (pid) await api.del(`/projects/${pid}`, { quiet: true }).catch(() => {})
  }

  if (!isStaff) return <div className="p-6">Only a coordinator can create projects.</div>
  const busy = ['creating', 'uploading', 'finishing', 'starting'].includes(phase)
  const pct = prog.size ? prog.received / prog.size : 0

  const addBulk = () => {
    const rows = bulk
      .split('\n')
      .map((l) => l.split(/[,\t=]/).map((x) => x.trim()))
      .filter((r) => r[0] && r[1])
      .map((r) => ({ source: r[0], target: r[1] }))
    setGloss((g) => [...g, ...rows])
    setBulk('')
  }

  return (
    <div className="mx-auto max-w-3xl p-4 sm:p-6">
      <h1 className="mt-0 font-display text-2xl font-semibold">New project</h1>
      <ol className="m-0 mb-5 flex list-none gap-2 p-0" aria-label="Steps">
        {STEPS.map((s, i) => (
          <li key={s} className="flex-1" aria-current={i === step ? 'step' : undefined}>
            <button
              className={cls('w-full rounded-r2 border px-2 py-1.5 text-left', i === step ? 'border-accent bg-s3 text-text' : 'border-s4 text-muted')}
              disabled={busy || i > step}
              onClick={() => setStep(i)}
            >
              <span className="mono mr-1 text-xs">{i + 1}</span> {s}
            </button>
          </li>
        ))}
      </ol>

      <div className="kt-card p-5">
        {step === 0 && (
          <>
            <Field label="Project name" htmlFor="pname">
              <input id="pname" className="kt-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Episode 12 trailer" autoFocus />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Source language (spoken in the video)" htmlFor="src" hint={src === 'auto' ? 'Dubbing Studio listens and finds the language itself.' : undefined}>
                <LanguagePicker
                  id="src"
                  label="Source language"
                  withAuto
                  languages={L}
                  value={src}
                  blocked={(l) => (l.transcribe === false ? 'Subtitles only' : null)}
                  onChange={(c) => {
                    setSrc(c)
                    setSubs((s) => s.filter((x) => x !== c))
                  }}
                />
              </Field>
              <Field label="Dub language (what you will hear)" htmlFor="dub" hint={src === dub ? <span className="text-danger">Pick a different language from the source.</span> : undefined}>
                <LanguagePicker
                  id="dub"
                  label="Dub language"
                  languages={L}
                  value={dub}
                  blocked={(l) => (l.voice === false ? 'Subtitles only' : null)}
                  onChange={(c) => {
                    setDub(c)
                    setSubs((s) => s.filter((x) => x !== c))
                  }}
                />
              </Field>
            </div>
            <fieldset className="mb-3 border-0 p-0">
              <legend className="kt-label">Subtitles</legend>
              <p className="mb-2 mt-0 text-xs text-muted">
                Subtitles in the dub language ({langName(dub)}) and in the original language ({langName(src)}) are always made. Add any other languages
                you need here. Inside the studio you can choose which one to show.
              </p>
              <div className="flex flex-wrap items-center gap-2">
                {subs.map((c) => (
                  <span key={c} className="flex items-center gap-1.5 rounded-r2 border border-s4 bg-s1 px-2 py-0.5 text-sm">
                    <LanguageFlag code={c} />
                    {langName(c)}
                    <button type="button" className="text-muted hover:text-text" aria-label={`Remove ${langName(c)} subtitles`} onClick={() => setSubs((s) => s.filter((x) => x !== c))}>
                      <Trash2 size={12} />
                    </button>
                  </span>
                ))}
                <LanguageSearch
                  label="Add a subtitle language"
                  placeholder="+ Add a subtitle language (type to search)"
                  className="min-w-[16rem] flex-1"
                  languages={subChoices}
                  onPick={(code) => setSubs((s) => (s.includes(code) ? s : [...s, code]))}
                />
              </div>
            </fieldset>
            <fieldset className="border-0 p-0">
              <legend className="kt-label">How much human review?</legend>
              <div className="grid gap-2">
                {MODES.map((m) => (
                  <label key={m.id} className={cls('flex cursor-pointer gap-3 rounded-r3 border p-3', mode === m.id ? 'border-accent bg-s3' : 'border-s4')}>
                    <input type="radio" name="mode" checked={mode === m.id} onChange={() => setMode(m.id)} className="mt-1" />
                    <span>
                      <strong>{m.title}</strong>
                      <span className="block text-muted">{m.text}</span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          </>
        )}

        {step === 1 && (
          <>
            <input ref={drop} type="file" accept="video/*,audio/*,.mkv,.mov,.mxf" className="hidden" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            <div
              className="grid cursor-pointer place-items-center gap-2 rounded-r3 border-2 border-dashed border-s5 p-10 text-center hover:border-accent"
              role="button"
              tabIndex={0}
              aria-label="Choose a video or audio file"
              onClick={() => drop.current?.click()}
              onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && drop.current?.click()}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault()
                const f = e.dataTransfer.files?.[0]
                if (f) setFile(f)
              }}
            >
              {file ? <FileVideo size={32} className="text-accent-soft" /> : <Upload size={32} className="text-faint" />}
              {file ? (
                <>
                  <strong>{file.name}</strong>
                  <span className="text-muted">
                    {bytes(file.size)}
                    {duration ? `, ${Math.floor(duration / 60)}:${String(Math.round(duration % 60)).padStart(2, '0')} long` : ''}
                  </span>
                  <span className="text-xs text-faint">Click or drop to choose a different file.</span>
                </>
              ) : (
                <>
                  <strong>Drop a video or audio file here, or click to choose</strong>
                  <span className="text-muted">Up to 2 GB. The upload can be paused and resumed.</span>
                </>
              )}
            </div>
          </>
        )}

        {step === 2 && (
          <>
            <Field label="Loudness (QC profile)" htmlFor="qc" hint={QC_PROFILES.find((p) => p.id === qc)?.hint}>
              <select id="qc" className="kt-select" value={qc} onChange={(e) => setQc(e.target.value)}>
                {QC_PROFILES.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </select>
            </Field>
            <h2 className="mb-1 text-sm font-semibold">Glossary</h2>
            <p className="mt-0 text-muted">Names and terms that must always be translated the same way. Optional.</p>
            {gloss.map((g, i) => (
              <div key={i} className="mb-2 flex gap-2">
                <input className="kt-input" aria-label={`Source term ${i + 1}`} value={g.source} onChange={(e) => setGloss((a) => a.map((x, j) => (j === i ? { ...x, source: e.target.value } : x)))} />
                <input className="kt-input deva" aria-label={`Translation ${i + 1}`} value={g.target} onChange={(e) => setGloss((a) => a.map((x, j) => (j === i ? { ...x, target: e.target.value } : x)))} />
                <Button variant="ghost" icon aria-label="Remove term" onClick={() => setGloss((a) => a.filter((_, j) => j !== i))}>
                  <Trash2 size={14} />
                </Button>
              </div>
            ))}
            <Button size="sm" onClick={() => setGloss((a) => [...a, { source: '', target: '' }])}>
              <Plus size={14} /> Add a term
            </Button>
            <details className="mt-3">
              <summary className="cursor-pointer text-muted">Paste many terms at once</summary>
              <textarea className="kt-textarea mt-2" aria-label="Paste glossary" placeholder={'one pair per line: source, target\nNoun, नाउन'} value={bulk} onChange={(e) => setBulk(e.target.value)} />
              <Button size="sm" className="mt-2" onClick={addBulk} disabled={!bulk.trim()}>
                Add pasted terms
              </Button>
            </details>
          </>
        )}

        {step === 3 && (
          <>
            <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5">
              <dt className="text-muted">Name</dt>
              <dd className="m-0">{name}</dd>
              <dt className="text-muted">Languages</dt>
              <dd className="m-0">
                {langName(src)} to {langName(dub)}
                {`, subtitles: ${[langName(dub), src === 'auto' ? 'original language' : langName(src), ...subs.map(langName)].join(', ')}`}
              </dd>
              <dt className="text-muted">Review mode</dt>
              <dd className="m-0">{MODE_LABEL[mode]}</dd>
              <dt className="text-muted">Loudness</dt>
              <dd className="m-0">{QC_PROFILES.find((p) => p.id === qc)?.label}</dd>
              <dt className="text-muted">File</dt>
              <dd className="m-0">{file ? `${file.name} (${bytes(file.size)})` : 'none'}</dd>
              <dt className="text-muted">Glossary</dt>
              <dd className="m-0">{gloss.filter((g) => g.source && g.target).length} terms</dd>
            </dl>
            <div className="mt-4 rounded-r3 border border-s4 bg-s1 p-3" aria-live="polite">
              <strong>Estimated cost and time</strong>
              <p className="mb-0 mt-1 text-muted">
                {est
                  ? `Roughly $${est.cost.toFixed(2)} and ${est.time} minutes with paid services (transcription, translation, voice). With the built-in test services the cost is $0. This is a rough guide; the real figure is shown under Admin, Usage.`
                  : 'Choose a video to see an estimate.'}
              </p>
            </div>
            {(busy || phase === 'paused' || phase === 'error') && (
              <div className="mt-4" aria-live="polite">
                <div className="mb-1 flex items-center justify-between">
                  <span>
                    {phase === 'creating' && 'Creating project'}
                    {phase === 'uploading' && `Uploading ${bytes(prog.received)} of ${bytes(prog.size)}`}
                    {phase === 'finishing' && 'Checking the file'}
                    {phase === 'starting' && 'Starting the pipeline'}
                    {phase === 'paused' && 'Paused'}
                    {phase === 'error' && 'Stopped'}
                  </span>
                  <span className="mono">{Math.round(pct * 100)}%</span>
                </div>
                <ProgressBar value={pct} label="Upload progress" />
                {msg && (
                  <p role="alert" className={phase === 'error' ? 'text-danger' : 'text-muted'}>
                    {msg}
                  </p>
                )}
              </div>
            )}
          </>
        )}
      </div>

      <div className="mt-4 flex items-center gap-2">
        <Button disabled={step === 0 || busy} onClick={() => setStep(step - 1)}>
          Back
        </Button>
        <span className="flex-1" />
        {step < 3 && (
          <Button variant="primary" disabled={!valid[step]} onClick={() => setStep(step + 1)}>
            Next
          </Button>
        )}
        {step === 3 && (
          <>
            {busy && <Button variant="danger" onClick={cancel}>Pause upload</Button>}
            {(phase === 'paused' || phase === 'error') && (
              <>
                <Button variant="danger" onClick={discard}>
                  Discard
                </Button>
                <Button variant="primary" onClick={run}>
                  <CheckCircle2 size={15} /> Resume
                </Button>
              </>
            )}
            {phase === 'idle' && (
              <Button variant="primary" disabled={!file || !name.trim()} onClick={run}>
                Create and start
              </Button>
            )}
            {busy && <Spinner label="Working" />}
          </>
        )}
      </div>
    </div>
  )
}
