import { useEffect, useRef, useState } from 'react'
import { Mic, Square } from 'lucide-react'
import { api } from '../lib/api'
import type { Speaker, Voice } from '../lib/types'
import { Button, Field, Modal } from './ui'
import { tc } from '../lib/format'
import { toast } from '../state/ui'

export type CloneTarget = { kind: 'speaker'; projectId: string; speaker: Speaker } | { kind: 'upload'; language: string }

interface SampleLine {
  segment_id: string
  start_ms: number
  end_ms: number
  text: string
}

/** Consent is mandatory before anything is created: who agreed, to what, with a signed document. */
export default function CloneWizard({ target, onClose, onDone }: { target: CloneTarget; onClose: () => void; onDone: (v: Voice | null) => void }) {
  const [step, setStep] = useState(0)
  const [who, setWho] = useState('')
  const [scope, setScope] = useState('Use of this voice to dub the content in this workspace')
  const [doc, setDoc] = useState<File | null>(null)
  const [agree, setAgree] = useState(false)
  const [consentId, setConsentId] = useState('')
  const [name, setName] = useState(target.kind === 'speaker' ? `${target.speaker.name} (clone)` : '')
  const [lines, setLines] = useState<SampleLine[]>([])
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [seconds, setSeconds] = useState(0)
  const [warn, setWarn] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [lang, setLang] = useState(target.kind === 'upload' ? target.language : 'hi')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ voice: Voice | null; preview_url?: string | null; fallback?: boolean; banner?: string; warning?: string } | null>(null)
  const [recording, setRecording] = useState(false)
  const rec = useRef<MediaRecorder | null>(null)
  const stream = useRef<MediaStream | null>(null)

  useEffect(
    () => () => {
      stream.current?.getTracks().forEach((t) => t.stop())
    },
    [],
  )

  const makeConsent = async () => {
    if (!doc) return
    setBusy(true)
    try {
      const fd = new FormData()
      fd.append('consenter', who)
      fd.append('scope', scope)
      fd.append('document', doc)
      if (target.kind === 'speaker') {
        fd.append('project_id', target.projectId)
        fd.append('speaker_id', target.speaker.id)
      }
      const c = await api.post<{ id: string }>('/consents', fd)
      setConsentId(c.id)
      if (target.kind === 'speaker') {
        const s = await api.get<{ lines: SampleLine[]; seconds: number; warning: string; cross_language: boolean }>(`/projects/${target.projectId}/speakers/${target.speaker.id}/clone-sample`)
        setLines(s.lines)
        setPicked(new Set(s.lines.map((l) => l.segment_id)))
        setSeconds(s.seconds)
        setWarn(s.cross_language ? 'This project changes language. Cloning across languages can drift in accent.' : '')
      }
      setStep(1)
    } catch {
      /* toast shown */
    } finally {
      setBusy(false)
    }
  }

  const record = async () => {
    if (recording) {
      rec.current?.stop()
      return
    }
    try {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true })
      stream.current = s
      const mr = new MediaRecorder(s)
      const chunks: BlobPart[] = []
      mr.ondataavailable = (e) => chunks.push(e.data)
      mr.onstop = () => {
        setFiles((f) => [...f, new File(chunks, `recording-${f.length + 1}.webm`, { type: mr.mimeType })])
        s.getTracks().forEach((t) => t.stop())
        setRecording(false)
      }
      mr.start()
      rec.current = mr
      setRecording(true)
    } catch {
      toast.warn('The microphone is not available. Allow microphone access in the browser, or upload a file instead.')
    }
  }

  const create = async () => {
    setBusy(true)
    try {
      if (target.kind === 'speaker') {
        const r = await api.post<NonNullable<typeof result>>(`/projects/${target.projectId}/speakers/${target.speaker.id}/clone`, { consent_id: consentId, name, segment_ids: [...picked] })
        setResult(r)
      } else {
        const fd = new FormData()
        fd.append('name', name)
        fd.append('consent_id', consentId)
        fd.append('language', lang)
        files.forEach((f) => fd.append('files', f))
        const v = await api.post<Voice>('/voices/clone-upload', fd)
        setResult({ voice: v })
      }
      setStep(2)
    } catch {
      /* toast shown */
    } finally {
      setBusy(false)
    }
  }

  const finish = () => {
    onDone(result?.voice ?? null)
    onClose()
  }
  const consentOk = who.trim().length >= 2 && scope.trim().length >= 3 && !!doc && agree
  const sampleOk = name.trim() && (target.kind === 'speaker' ? picked.size > 0 : files.length > 0)

  return (
    <Modal
      title="Create a voice"
      onClose={onClose}
      width={640}
      footer={
        step === 0 ? (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button variant="primary" busy={busy} disabled={!consentOk} onClick={makeConsent}>
              Record consent and continue
            </Button>
          </>
        ) : step === 1 ? (
          <>
            <Button onClick={() => setStep(0)}>Back</Button>
            <Button variant="primary" busy={busy} disabled={!sampleOk} onClick={create}>
              Create voice
            </Button>
          </>
        ) : (
          <Button variant="primary" onClick={finish}>
            Done
          </Button>
        )
      }
    >
      <ol className="m-0 mb-3 flex list-none gap-2 p-0 text-xs text-muted" aria-label="Steps">
        {['Consent', 'Sample', 'Result'].map((s, i) => (
          <li key={s} className={i === step ? 'font-semibold text-text' : ''} aria-current={i === step ? 'step' : undefined}>
            {i + 1}. {s}
          </li>
        ))}
      </ol>
      {step === 0 && (
        <>
          <p className="mt-0 rounded-r2 bg-s2 p-2 text-muted">You must hold the rights to clone this person's voice. Nothing is created until consent is recorded. The signed document is stored encrypted.</p>
          <Field label="Who is giving consent (full name)" htmlFor="c-who">
            <input id="c-who" className="kt-input" value={who} onChange={(e) => setWho(e.target.value)} autoFocus />
          </Field>
          <Field label="What they agreed to" htmlFor="c-scope">
            <input id="c-scope" className="kt-input" value={scope} onChange={(e) => setScope(e.target.value)} />
          </Field>
          <Field label="Signed consent document (PDF or image, up to 10 MB)" htmlFor="c-doc">
            <input id="c-doc" type="file" accept=".pdf,image/*" onChange={(e) => setDoc(e.target.files?.[0] ?? null)} />
          </Field>
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={agree} onChange={(e) => setAgree(e.target.checked)} />I confirm that this person has agreed to have their voice cloned for this purpose.
          </label>
        </>
      )}
      {step === 1 && (
        <>
          <Field label="Name for the new voice" htmlFor="c-name">
            <input id="c-name" className="kt-input" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          {target.kind === 'speaker' ? (
            <>
              <p className="m-0 mb-1 text-muted">Clean single-speaker lines found: about {seconds} s of audio. Untick any line you do not want to use.</p>
              {warn && <p className="mt-0 text-warn">{warn}</p>}
              <ul className="m-0 max-h-56 list-none overflow-auto p-0">
                {lines.map((l) => (
                  <li key={l.segment_id}>
                    <label className="flex items-center gap-2 border-b border-s3 py-1">
                      <input
                        type="checkbox"
                        checked={picked.has(l.segment_id)}
                        onChange={(e) =>
                          setPicked((p) => {
                            const n = new Set(p)
                            if (e.target.checked) n.add(l.segment_id)
                            else n.delete(l.segment_id)
                            return n
                          })
                        }
                      />
                      <span className="mono text-xs text-muted">{tc(l.start_ms / 1000)}</span>
                      <span className="truncate">{l.text}</span>
                    </label>
                  </li>
                ))}
                {!lines.length && <li className="text-muted">No clean lines were found. Upload a sample from the Voices page instead.</li>}
              </ul>
            </>
          ) : (
            <>
              <Field label="Language" htmlFor="c-lang">
                <select id="c-lang" className="kt-select" value={lang} onChange={(e) => setLang(e.target.value)}>
                  <option value="hi">Hindi</option>
                  <option value="en">English</option>
                </select>
              </Field>
              <Field label="Audio samples (up to 5 files, clean speech, 1 minute or more is best)" htmlFor="c-files">
                <input id="c-files" type="file" accept="audio/*,video/*" multiple onChange={(e) => setFiles([...(e.target.files ?? [])].slice(0, 5))} />
              </Field>
              <Button onClick={record} aria-pressed={recording}>
                {recording ? <Square size={14} /> : <Mic size={14} />} {recording ? 'Stop recording' : 'Record from microphone'}
              </Button>
              {files.length > 0 && <p className="mb-0 text-muted">{files.map((f) => f.name).join(', ')}</p>}
            </>
          )}
        </>
      )}
      {step === 2 && result && (
        <div aria-live="polite">
          {result.banner && <p className="mt-0 rounded-r2 border border-warn p-2 text-warn">{result.banner}</p>}
          {result.voice ? (
            <p className="mt-0">
              Voice <strong>{result.voice.name}</strong> is ready{target.kind === 'speaker' ? ' and assigned to this speaker' : ''}.
            </p>
          ) : (
            <p className="mt-0">No voice was created.</p>
          )}
          {result.warning && <p className="text-warn">{result.warning}</p>}
          {result.preview_url && <audio controls src={result.preview_url} className="w-full" />}
        </div>
      )}
    </Modal>
  )
}
