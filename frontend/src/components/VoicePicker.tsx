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

export default function VoicePicker({ title, language, segmentId, onPick, onClose, current }: { title: string; language: string; segmentId?: string; onPick: (v: Voice) => void | Promise<void>; onClose: () => void; current?: string | null }) {
  const [q, setQ] = useState('')
  const [gender, setGender] = useState('')
  const dq = useDebounced(q)
  const { data, loading } = useFetch<Page<Voice>>('/voices', { scope: 'mine', q: dq, gender, page_size: 100 })
  const pv = usePreviewPlayer()
  return (
    <Modal title={title} onClose={onClose} width={620}>
      <div className="mb-3 flex gap-2">
        <input className="kt-input" aria-label="Search voices" placeholder="Search voices" value={q} onChange={(e) => setQ(e.target.value)} autoFocus />
        <select className="kt-select !w-36" aria-label="Gender" value={gender} onChange={(e) => setGender(e.target.value)}>
          <option value="">Any gender</option>
          <option value="female">Female</option>
          <option value="male">Male</option>
        </select>
      </div>
      <p className="mt-0 text-xs text-muted">{segmentId ? "Preview speaks this speaker's own line." : 'Preview speaks a short sample sentence.'}</p>
      {loading && !data && <Skeleton className="h-32" />}
      <ul className="m-0 max-h-96 list-none overflow-auto p-0">
        {data?.items.map((v) => (
          <VoiceRow
            key={v.id}
            v={v}
            playing={pv.playing === v.id}
            loading={pv.loading === v.id}
            onPlay={() => pv.play(v.id, async () => (await api.post<{ url: string }>(`/voices/${v.id}/preview`, { segment_id: segmentId, language })).url)}
          >
            {current === v.id ? (
              <span className="kt-badge ok">in use</span>
            ) : (
              <Button size="sm" variant="primary" onClick={() => onPick(v)}>
                Use this voice
              </Button>
            )}
          </VoiceRow>
        ))}
        {data && !data.items.length && <li className="py-6 text-center text-muted">No voices match. Add voices from the Voices page first.</li>}
      </ul>
    </Modal>
  )
}
