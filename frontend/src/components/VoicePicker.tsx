import { useEffect, useRef, useState } from 'react'
import { Play, Square } from 'lucide-react'
import { api } from '../lib/api'
import { useFetch, useDebounced } from '../lib/hooks'
import type { Language, Page, Voice } from '../lib/types'
import { Button, Modal, Skeleton } from './ui'

/** Plays voice previews one at a time and releases the audio element on unmount. */
export function usePreviewPlayer() {
  const el = useRef<HTMLAudioElement | null>(null)
  const [playing, setPlaying] = useState<string | null>(null)
  const [loading, setLoading] = useState<string | null>(null)
  useEffect(
    () => () => {
      el.current?.pause()
      el.current = null
    },
    [],
  )
  const stop = () => {
    el.current?.pause()
    setPlaying(null)
  }
  const play = async (key: string, getUrl: () => Promise<string | null>) => {
    if (playing === key) return stop()
    stop()
    setLoading(key)
    try {
      const url = await getUrl()
      if (!url) return
      el.current ??= new Audio()
      el.current.src = url
      el.current.onended = () => setPlaying(null)
      await el.current.play()
      setPlaying(key)
    } catch {
      /* toast shown by the client */
    } finally {
      setLoading(null)
    }
  }
  return { play, stop, playing, loading }
}

/** Each language once, the one the voice was made for first. */
export function voiceLanguages(v: Voice): string[] {
  const own = String(v.caps?.primary_language ?? '').toLowerCase()
  const out: string[] = []
  for (const l of [own, ...(v.languages ?? [])].map((x) => String(x ?? '').toLowerCase())) if (l && !out.includes(l)) out.push(l)
  return out
}

export function VoiceRow({ v, children, onPlay, playing, loading }: { v: Voice; children?: React.ReactNode; onPlay: () => void; playing: boolean; loading: boolean }) {
  const own = String(v.caps?.primary_language ?? '')
  const langs = voiceLanguages(v)
  const about = String(v.caps?.style ?? '').trim()
  return (
    <li className="flex items-center gap-3 border-b border-s3 py-2">
      <Button icon size="sm" aria-label={`${playing ? 'Stop' : 'Preview'} ${v.name}`} busy={loading} onClick={onPlay}>
        {playing ? <Square size={12} /> : <Play size={12} />}
      </Button>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <strong className="truncate" title={v.name}>
            {v.name}
          </strong>
          <span className={`kt-badge ${v.source === 'clone' ? 'info' : ''}`}>{v.source === 'clone' ? 'our clone' : v.in_account ? 'in your account' : 'library'}</span>
          {own && <span className="kt-badge ok">native {langName(own)}</span>}
        </div>
        <div className="truncate text-xs text-muted">
          {[v.gender, v.age?.replace('_', ' '), v.accent, langs.slice(0, 6).map(langName).join(', ') + (langs.length > 6 ? ` +${langs.length - 6}` : '')].filter(Boolean).join(' · ')}
        </div>
        {about && (
          <div className="truncate text-xs text-muted" title={about}>
            {about}
          </div>
        )}
      </div>
      {children}
    </li>
  )
}

/** Languages the ElevenLabs voice library lists voices for (ISO 639-1). Names come from the browser, so every language reads properly. */
export const LIBRARY_LANGS = [
  'en', 'hi', 'bn', 'ta', 'te', 'mr', 'gu', 'kn', 'ml', 'pa', 'ur', 'or', 'as', 'ne', 'ar', 'zh', 'ja', 'ko', 'es', 'fr', 'de', 'it', 'pt', 'ru',
  'tr', 'pl', 'nl', 'sv', 'da', 'no', 'fi', 'cs', 'sk', 'hu', 'ro', 'bg', 'hr', 'sr', 'sl', 'uk', 'el', 'he', 'fa', 'id', 'ms', 'fil', 'vi',
  'th', 'sw', 'af', 'ca', 'et', 'lv', 'lt', 'is', 'ga', 'cy', 'gl', 'eu', 'kk', 'az', 'hy', 'ka', 'mk', 'bs', 'be', 'si', 'my', 'km', 'lo',
]
let names: Intl.DisplayNames | null = null
export function langName(code: string): string {
  if (!code) return ''
  try {
    names ??= new Intl.DisplayNames(['en'], { type: 'language' })
    return names.of(code) ?? code.toUpperCase()
  } catch {
    return code.toUpperCase()
  }
}

type LibPage = { items: Voice[]; page: number; has_more: boolean }
let accountSynced = false

/** Pick a voice from your account, or browse the whole ElevenLabs voice library page by page (a library voice is added to the
 * account when chosen). `speaker` presets the filters to the speaker's gender and age. */
export default function VoicePicker({
  title,
  language,
  segmentId,
  onPick,
  onClose,
  current,
  speaker,
}: {
  title: string
  language: string
  segmentId?: string
  onPick: (v: Voice) => void | Promise<void>
  onClose: () => void
  current?: string | null
  speaker?: { gender?: string; age?: string } | null
}) {
  const [tab, setTab] = useState<'mine' | 'library'>('library')
  const [q, setQ] = useState('')
  const [gender, setGender] = useState(speaker?.gender === 'male' || speaker?.gender === 'female' ? speaker.gender : '')
  const [age, setAge] = useState(libraryAge(speaker?.age))
  const [sort, setSort] = useState('usage_character_count_1y')
  const [libLang, setLibLang] = useState(language)
  const dq = useDebounced(q)
  const { data: allLangs } = useFetch<{ items: Language[] }>('/languages')
  const { data, loading, reload } = useFetch<Page<Voice>>('/voices', { scope: 'mine', q: dq, gender, age, language: '', page_size: 100 })
  const [lib, setLib] = useState<Voice[] | null>(null)
  const [libPage, setLibPage] = useState(0)
  const [libMore, setLibMore] = useState(false)
  const [libBusy, setLibBusy] = useState(false)
  const [libErr, setLibErr] = useState('')
  const [picking, setPicking] = useState<string | null>(null)
  const pv = usePreviewPlayer()
  const req = useRef(0)

  // once per visit, read the account again so names and labels are right (free: no voice is made)
  useEffect(() => {
    if (accountSynced) return
    accountSynced = true
    api
      .post('/voices/sync', {}, { quiet: true })
      .then(() => reload())
      .catch(() => {
        accountSynced = false
      })
  }, [reload])

  const loadLib = (page: number) => {
    const n = ++req.current
    setLibBusy(true)
    setLibErr('')
    api
      .post<LibPage>('/voices/explore', { language: libLang, q: dq, gender, age, sort, page, page_size: 50 }, { quiet: true })
      .then((r) => {
        if (n !== req.current) return
        setLib((old) => {
          const base = page === 0 ? [] : (old ?? [])
          const seen = new Set(base.map((v) => v.id))
          return [...base, ...r.items.filter((v) => !seen.has(v.id) && (seen.add(v.id), true))]
        })
        setLibPage(page)
        setLibMore(r.has_more)
      })
      .catch((e) => {
        if (n !== req.current) return
        if (page === 0) setLib([])
        setLibErr(e instanceof Error ? e.message : 'The voice library could not be searched.')
      })
      .finally(() => n === req.current && setLibBusy(false))
  }
  useEffect(() => {
    if (tab !== 'library') return
    loadLib(0)
    // a new search starts again from the first page
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, dq, gender, age, sort, libLang])

  const items = tab === 'mine' ? data?.items : lib
  const busy = tab === 'mine' ? loading && !data : libBusy && !lib?.length
  const choose = async (v: Voice) => {
    setPicking(v.id)
    try {
      await onPick(v)
    } finally {
      setPicking(null)
    }
  }
  const langs = [...new Set([language, ...(allLangs?.items ?? []).map((l) => l.code), ...LIBRARY_LANGS].filter(Boolean))]
  return (
    <Modal title={title} onClose={onClose} width={760}>
      <div className="mb-3 flex gap-1" role="tablist" aria-label="Where to look">
        <button role="tab" aria-selected={tab === 'library'} className="kt-btn sm" aria-pressed={tab === 'library'} onClick={() => setTab('library')}>
          Voice library
        </button>
        <button role="tab" aria-selected={tab === 'mine'} className="kt-btn sm" aria-pressed={tab === 'mine'} onClick={() => setTab('mine')}>
          My voices
        </button>
      </div>
      <div className="mb-3 flex flex-wrap gap-2">
        <input className="kt-input min-w-[160px] flex-1" aria-label="Search voices" placeholder="Search by name or description" value={q} onChange={(e) => setQ(e.target.value)} autoFocus />
        <select className="kt-select !w-32" aria-label="Gender" value={gender} onChange={(e) => setGender(e.target.value)}>
          <option value="">Any gender</option>
          <option value="female">Female</option>
          <option value="male">Male</option>
          <option value="neutral">Neutral</option>
        </select>
        <select className="kt-select !w-36" aria-label="Age" value={age} onChange={(e) => setAge(e.target.value)}>
          <option value="">Any age</option>
          <option value="young">Young</option>
          <option value="middle_aged">Middle aged</option>
          <option value="old">Older</option>
        </select>
        {tab === 'library' && (
          <>
            <select className="kt-select !w-40" aria-label="Language" value={libLang} onChange={(e) => setLibLang(e.target.value)}>
              {langs.map((l) => (
                <option key={l} value={l}>
                  {langName(l)}
                </option>
              ))}
              <option value="">Any language</option>
            </select>
            <select className="kt-select !w-36" aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value)}>
              <option value="usage_character_count_1y">Most used</option>
              <option value="trending">Trending</option>
              <option value="cloned_by_count">Most added</option>
              <option value="created_date">Newest</option>
            </select>
          </>
        )}
      </div>
      {tab === 'library' ? (
        <p className="mt-0 text-xs text-muted">
          {libLang ? `Voices made for ${langName(libLang)}` : 'Voices in every language'} from the whole Dubbing Studio voice library. The sample is the voice's own demo. Choosing a voice adds it to My voices, so check its licence for commercial use.
        </p>
      ) : (
        <p className="mt-0 text-xs text-muted">{segmentId ? "Preview speaks this speaker's own line." : 'Preview speaks a short sample sentence.'}</p>
      )}
      {libErr && tab === 'library' && (
        <div role="alert" className="mb-2 rounded-md border border-warn/60 bg-warn/10 p-2 text-xs">
          {libErr}
        </div>
      )}
      {busy && (
        <div role="status" className="text-xs text-muted">
          {tab === 'library' ? 'Searching the voice library…' : 'Loading your voices…'}
          <Skeleton className="mt-1 h-32" />
        </div>
      )}
      <ul className="m-0 max-h-96 list-none overflow-auto p-0">
        {items?.map((v) => (
          <VoiceRow
            key={v.id}
            v={v}
            playing={pv.playing === v.id}
            loading={pv.loading === v.id}
            onPlay={() => pv.play(v.id, async () => (await api.post<{ url: string }>(`/voices/${v.id}/preview`, { segment_id: v.in_account ? segmentId : undefined, language })).url)}
          >
            {current === v.id ? (
              <span className="kt-badge ok">in use</span>
            ) : (
              <Button size="sm" variant="primary" busy={picking === v.id} disabled={!!picking && picking !== v.id} onClick={() => void choose(v)}>
                {v.in_account ? 'Use this voice' : 'Add and use'}
              </Button>
            )}
          </VoiceRow>
        ))}
        {tab === 'library' && libMore && (
          <li className="py-3 text-center">
            <Button size="sm" busy={libBusy} onClick={() => loadLib(libPage + 1)}>
              Show more voices
            </Button>
          </li>
        )}
        {items && !items.length && !busy && (
          <li className="py-6 text-center text-muted">{tab === 'library' ? 'No library voices match these filters. Try fewer filters or another word.' : 'No voices match. Try the Voice library tab.'}</li>
        )}
      </ul>
    </Modal>
  )
}

/** Our speaker ages in the library's words (the library has no "child": young is the nearest). */
export function libraryAge(age?: string | null): string {
  return ({ child: 'young', young: 'young', adult: 'middle_aged', senior: 'old' } as Record<string, string>)[age ?? ''] ?? ''
}
