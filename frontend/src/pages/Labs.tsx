import { useMemo, useState } from 'react'
import { Eye, EyeOff, Star } from 'lucide-react'
import { api } from '../lib/api'
import { serviceLabel } from '../lib/brand'
import { useFetch } from '../lib/hooks'
import type { Language, Page, Project, Voice } from '../lib/types'
import { Button, Field, Tabs } from '../components/ui'
import { toast } from '../state/ui'
import { useAuth } from '../state/auth'

interface ConnectorsOut {
  kinds: { kind: string; active: string; available: string[] }[]
}
interface Card {
  key: string
  label: string
  detail: string
  urls: { name: string; url: string }[]
  error?: string
  meta: string
}

function shuffle<T>(a: T[]): T[] {
  const r = [...a]
  for (let i = r.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1))
    ;[r[i], r[j]] = [r[j], r[i]]
  }
  return r
}

function Stars({ value, onChange, label }: { value: number; onChange: (n: number) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="flex gap-0.5">
      {[1, 2, 3, 4, 5].map((n) => (
        <button key={n} role="radio" aria-checked={value === n} aria-label={`${n} star${n > 1 ? 's' : ''}`} className="kt-btn ghost icon sm" onClick={() => onChange(n)}>
          <Star size={15} fill={n <= value ? 'currentColor' : 'none'} />
        </button>
      ))}
    </div>
  )
}

function Results({ kind, cards }: { kind: 'tts' | 'separation'; cards: Card[] }) {
  const [blind, setBlind] = useState(true)
  const [ratings, setRatings] = useState<Record<string, number>>({})
  const [note, setNote] = useState('')
  const order = useMemo(() => shuffle(cards.map((_, i) => i)), [cards])
  const shown = order.map((i) => cards[i])
  const submit = async () => {
    await api.post('/labs/rate', { kind, ratings, note }).catch(() => null)
    toast.success('Ratings saved.')
    setBlind(false)
  }
  if (!cards.length) return null
  return (
    <div className="mt-4">
      <div className="mb-2 flex items-center gap-3">
        <h2 className="m-0 text-base font-semibold">Results</h2>
        <Button size="sm" aria-pressed={blind} onClick={() => setBlind(!blind)}>
          {blind ? <EyeOff size={14} /> : <Eye size={14} />} Blind mode {blind ? 'on' : 'off'}
        </Button>
      </div>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {shown.map((c, i) => (
          <div key={c.key} className="kt-card p-3">
            <div className="mb-1 flex items-center justify-between">
              <strong>{blind ? `Option ${String.fromCharCode(65 + i)}` : c.label}</strong>
              {!blind && <span className="text-xs text-muted">{c.detail}</span>}
            </div>
            {c.error ? (
              <p className="text-danger">{c.error}</p>
            ) : (
              c.urls.map((u) => (
                <div key={u.name} className="mb-1">
                  <div className="text-xs text-muted">{u.name}</div>
                  <audio controls preload="none" src={u.url} className="w-full" />
                </div>
              ))
            )}
            {!blind && <div className="mono text-xs text-faint">{c.meta}</div>}
            <Stars label={`Rate ${blind ? `option ${String.fromCharCode(65 + i)}` : c.label}`} value={ratings[c.key] ?? 0} onChange={(n) => setRatings({ ...ratings, [c.key]: n })} />
          </div>
        ))}
      </div>
      <Field label="Notes" htmlFor="lab-note">
        <input id="lab-note" className="kt-input mt-2" value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      <Button variant="primary" onClick={submit} disabled={!Object.keys(ratings).length}>
        Save ratings and reveal
      </Button>
    </div>
  )
}

function TtsLab() {
  const { data: voices } = useFetch<Page<Voice>>('/voices', { scope: 'mine', page_size: 100 })
  const { data: conn } = useFetch<ConnectorsOut>('/admin/connectors')
  const [text, setText] = useState('')
  const [lang, setLang] = useState('hi')
  const { data: langs } = useFetch<{ items: Language[] }>('/languages')
  const [picked, setPicked] = useState<string[]>([])
  const [provider, setProvider] = useState('')
  const [emotions, setEmotions] = useState('neutral')
  const [busy, setBusy] = useState(false)
  const [cards, setCards] = useState<Card[]>([])
  const providers = conn?.kinds.find((k) => k.kind === 'tts')?.available ?? []
  const run = async () => {
    setBusy(true)
    try {
      const variants = emotions.split(',').map((e) => e.trim()).filter(Boolean).map((e) => ({ emotion: e }))
      const r = await api.post<{ results: any[] }>('/labs/tts', { text, language: lang, targets: picked.map((v) => ({ voice_id: v, provider: provider || undefined })), variants })
      setCards(
        r.results.map((x, i) => ({
          key: `${i}`,
          label: `${x.voice}${x.variant?.emotion ? ` (${x.variant.emotion})` : ''}`,
          detail: serviceLabel(x.provider),
          urls: x.url ? [{ name: 'Audio', url: x.url }] : [],
          error: x.error,
          meta: x.url ? `${x.duration?.toFixed(1)} s, ${x.latency_ms} ms, about $${x.est_cost_usd}` : '',
        })),
      )
    } catch {
      /* toast */
    } finally {
      setBusy(false)
    }
  }
  return (
    <div>
      <Field label="Line to speak" htmlFor="lab-text">
        <textarea id="lab-text" lang={lang} dir="auto" className="kt-textarea deva" value={text} onChange={(e) => setText(e.target.value)} maxLength={400} />
      </Field>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Language" htmlFor="lab-l">
          <select id="lab-l" className="kt-select" value={lang} onChange={(e) => setLang(e.target.value)}>
            {(langs?.items ?? [
              { code: 'hi', name: 'Hindi' },
              { code: 'en', name: 'English' },
            ]).map((l) => (
              <option key={l.code} value={l.code}>
                {l.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Provider" htmlFor="lab-p">
          <select id="lab-p" className="kt-select" value={provider} onChange={(e) => setProvider(e.target.value)}>
            <option value="">Active voice engine</option>
            {providers.map((p) => (
              <option key={p} value={p}>
                {serviceLabel(p)}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Delivery variants (comma separated emotions)" htmlFor="lab-e">
          <input id="lab-e" className="kt-input" value={emotions} onChange={(e) => setEmotions(e.target.value)} />
        </Field>
      </div>
      <fieldset className="mb-3 border-0 p-0">
        <legend className="kt-label">Voices to compare (up to 8)</legend>
        <div className="flex flex-wrap gap-2">
          {voices?.items.map((v) => (
            <label key={v.id} className={`kt-btn sm ${picked.includes(v.id) ? 'primary' : ''}`}>
              <input type="checkbox" className="sr-only" checked={picked.includes(v.id)} onChange={(e) => setPicked((p) => (e.target.checked ? [...p, v.id].slice(0, 8) : p.filter((x) => x !== v.id)))} />
              {v.name}
            </label>
          ))}
        </div>
      </fieldset>
      <Button variant="primary" busy={busy} disabled={!text.trim() || !picked.length} onClick={run}>
        Generate
      </Button>
      <Results kind="tts" cards={cards} />
    </div>
  )
}

function SepLab() {
  const { data: projects } = useFetch<Page<Project>>('/projects', { page_size: 100 })
  const { data: conn } = useFetch<ConnectorsOut>('/admin/connectors')
  const [pid, setPid] = useState('')
  const [start, setStart] = useState(0)
  const [dur, setDur] = useState(20)
  const [picked, setPicked] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [cards, setCards] = useState<Card[]>([])
  const avail = conn?.kinds.find((k) => k.kind === 'separation')?.available ?? ['fake']
  const run = async () => {
    setBusy(true)
    try {
      const r = await api.post<{ results: any[] }>('/labs/separation', { project_id: pid, start, duration: dur, connectors: picked.length ? picked : [avail[0]] })
      setCards(
        r.results.map((x, i) => ({
          key: `${i}`,
          label: x.label ?? serviceLabel(x.connector),
          detail: x.device ?? '',
          urls: x.vocals_url ? [{ name: 'Voice', url: x.vocals_url }, { name: 'Background', url: x.background_url }] : [],
          error: x.error,
          meta: x.seconds ? `${x.seconds} s to process` : '',
        })),
      )
    } catch {
      /* toast */
    } finally {
      setBusy(false)
    }
  }
  return (
    <div>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Project (must have finished the extract step)" htmlFor="sl-p">
          <select id="sl-p" className="kt-select" value={pid} onChange={(e) => setPid(e.target.value)}>
            <option value="">Choose</option>
            {projects?.items.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Start (s)" htmlFor="sl-s">
          <input id="sl-s" type="number" min="0" className="kt-input" value={start} onChange={(e) => setStart(Number(e.target.value))} />
        </Field>
        <Field label="Length (s, up to 60)" htmlFor="sl-d">
          <input id="sl-d" type="number" min="1" max="60" className="kt-input" value={dur} onChange={(e) => setDur(Number(e.target.value))} />
        </Field>
      </div>
      <fieldset className="mb-3 border-0 p-0">
        <legend className="kt-label">Separators to compare (up to 4)</legend>
        <div className="flex flex-wrap gap-2">
          {avail.map((a) => (
            <label key={a} className={`kt-btn sm ${picked.includes(a) ? 'primary' : ''}`}>
              <input type="checkbox" className="sr-only" checked={picked.includes(a)} onChange={(e) => setPicked((p) => (e.target.checked ? [...p, a].slice(0, 4) : p.filter((x) => x !== a)))} />
              {serviceLabel(a)}
            </label>
          ))}
        </div>
      </fieldset>
      <Button variant="primary" busy={busy} disabled={!pid} onClick={run}>
        Separate clip
      </Button>
      <Results kind="separation" cards={cards} />
    </div>
  )
}

export default function Labs() {
  const { isStaff } = useAuth()
  const [tab, setTab] = useState<'tts' | 'sep'>('tts')
  if (!isStaff) return <div className="p-6">Labs are for coordinators and admins.</div>
  return (
    <div className="mx-auto max-w-5xl p-4 sm:p-6">
      <h1 className="mt-0 font-display text-2xl font-semibold">Labs</h1>
      <p className="text-muted">Compare voices or separation tools on the same material. Blind mode hides which is which until you have rated them.</p>
      <Tabs<'tts' | 'sep'>
        label="Labs"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: 'tts', label: 'TTS Lab' },
          { id: 'sep', label: 'Separation Lab' },
        ]}
      />
      <div className="pt-4">{tab === 'tts' ? <TtsLab /> : <SepLab />}</div>
    </div>
  )
}
