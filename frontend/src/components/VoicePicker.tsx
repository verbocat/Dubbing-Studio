import { useEffect, useRef, useState } from 'react'
import { Play, Square } from 'lucide-react'
import { api } from '../lib/api'
import { useFetch, useDebounced } from '../lib/hooks'
import type { Page, Voice } from '../lib/types'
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

export function VoiceRow({ v, children, onPlay, playing, loading }: { v: Voice; children?: React.ReactNode; onPlay: () => void; playing: boolean; loading: boolean }) {
  return (
    <li className="flex items-center gap-3 border-b border-s3 py-2">
      <Button icon size="sm" aria-label={`${playing ? 'Stop' : 'Preview'} ${v.name}`} busy={loading} onClick={onPlay}>
        {playing ? <Square size={12} /> : <Play size={12} />}
      </Button>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <strong className="truncate">{v.name}</strong>
          <span className={`kt-badge ${v.source === 'clone' ? 'info' : ''}`}>{v.source === 'clone' ? 'our clone' : 'library'}</span>
        </div>
        <div className="truncate text-xs text-muted">
          {[v.provider, v.gender, v.age, v.accent, v.languages?.join('/')].filter(Boolean).join(', ')}
        </div>
      </div>
      {children}
    </li>
  )
}

const LANG_NAMES: Record<string, string> = { hi: 'Hindi', en: 'English', ta: 'Tamil', te: 'Telugu', bn: 'Bengali', mr: 'Marathi', gu: 'Gujarati', kn: 'Kannada', ml: 'Malayalam', pa: 'Punjabi', ur: 'Urdu' }

/** Pick a voice from your account, or browse the whole ElevenLabs voice library (a library voice is added to the account when chosen). */
export default function VoicePicker({ title, language, segmentId, onPick, onClose, current }: { title: string; language: string; segmentId?: string; onPick: (v: Voice) => void | Promise<void>; onClose: () => void; current?: string | null }) {
  const [tab, setTab] = useState<'mine' | 'library'>('mine')
  const [q, setQ] = useState('')
  const [gender, setGender] = useState('')
  const [age, setAge] = useState('')
  const [libLang, setLibLang] = useState(language)
  const dq = useDebounced(q)
  const { data, loading } = useFetch<Page<Voice>>('/voices', { scope: 'mine', q: dq, gender, page_size: 100 })
  const [lib, setLib] = useState<Voice[] | null>(null)
  const [libBusy, setLibBusy] = useState(false)
  const [libErr, setLibErr] = useState('')
  const [picking, setPicking] = useState<string | null>(null)
  const pv = usePreviewPlayer()

  useEffect(() => {
    if (tab !== 'library') return
    let dead = false
    setLibBusy(true)
    setLibErr('')
    api
      .post<{ items: Voice[] }>('/voices/explore', { language: libLang, q: dq, gender, age }, { quiet: true })
      .then((r) => !dead && setLib(r.items))
      .catch((e) => {
        if (dead) return
        setLib([])
        setLibErr(e instanceof Error ? e.message : 'The voice library could not be searched.')
      })
      .finally(() => !dead && setLibBusy(false))
    return () => {
      dead = true
    }
  }, [tab, dq, gender, age, libLang])

  const items = tab === 'mine' ? data?.items : lib?.filter((v) => !libLang || (v.languages ?? []).includes(libLang) || v.in_account)
  const busy = tab === 'mine' ? loading && !data : libBusy && !lib
  const choose = async (v: Voice) => {
    setPicking(v.id)
    try {
      await onPick(v)
    } finally {
      setPicking(null)
    }
  }
  return (
    <Modal title={title} onClose={onClose} width={680}>
      <div className="mb-3 flex gap-1" role="tablist" aria-label="Where to look">
        <button role="tab" aria-selected={tab === 'mine'} className="kt-btn sm" aria-pressed={tab === 'mine'} onClick={() => setTab('mine')}>
          My voices
        </button>
        <button role="tab" aria-selected={tab === 'library'} className="kt-btn sm" aria-pressed={tab === 'library'} onClick={() => setTab('library')}>
          ElevenLabs library
        </button>
      </div>
      <div className="mb-3 flex flex-wrap gap-2">
        <input className="kt-input min-w-[160px] flex-1" aria-label="Search voices" placeholder="Search voices" value={q} onChange={(e) => setQ(e.target.value)} autoFocus />
        <select className="kt-select !w-32" aria-label="Gender" value={gender} onChange={(e) => setGender(e.target.value)}>
          <option value="">Any gender</option>
          <option value="female">Female</option>
          <option value="male">Male</option>
        </select>
        {tab === 'library' && (
          <>
            <select className="kt-select !w-36" aria-label="Age" value={age} onChange={(e) => setAge(e.target.value)}>
              <option value="">Any age</option>
              <option value="young">Young</option>
              <option value="middle_aged">Middle aged</option>
              <option value="old">Older</option>
            </select>
            <select className="kt-select !w-36" aria-label="Language" value={libLang} onChange={(e) => setLibLang(e.target.value)}>
              {[...new Set([language, 'en', ...Object.keys(LANG_NAMES)])].map((l) => (
                <option key={l} value={l}>
                  {LANG_NAMES[l] ?? l.toUpperCase()}
                </option>
              ))}
              <option value="">Any language</option>
            </select>
          </>
        )}
      </div>
      {tab === 'library' ? (
        <p className="mt-0 text-xs text-muted">
          These are voices made for {LANG_NAMES[libLang] ?? 'this language'} by other creators. The sample is the voice service's own. Choosing a voice adds it to your ElevenLabs account, so check its licence for commercial use.
        </p>
      ) : (
        <p className="mt-0 text-xs text-muted">{segmentId ? "Preview speaks this speaker's own line." : 'Preview speaks a short sample sentence.'}</p>
      )}
      {libErr && tab === 'library' && (
        <div role="alert" className="mb-2 rounded-md border border-warn/60 bg-warn/10 p-2 text-xs">
          {libErr}
        </div>
      )}
      {busy && <Skeleton className="h-32" />}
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
              <div className="flex shrink-0 items-center gap-2">
                {!v.in_account && <span className="kt-badge">not in your account yet</span>}
                <Button size="sm" variant="primary" busy={picking === v.id} onClick={() => void choose(v)}>
                  {v.in_account ? 'Use this voice' : 'Add and use'}
                </Button>
              </div>
            )}
          </VoiceRow>
        ))}
        {items && !items.length && !busy && (
          <li className="py-6 text-center text-muted">{tab === 'library' ? 'No library voices match these filters.' : 'No voices match. Try the ElevenLabs library tab.'}</li>
        )}
      </ul>
    </Modal>
  )
}
