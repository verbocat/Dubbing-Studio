import { useEffect, useRef, useState } from 'react'
import WaveSurfer from 'wavesurfer.js'
import { Pause, Play } from 'lucide-react'
import { Button } from './ui'

/** WaveSurfer player for one clip. The instance is destroyed on unmount or when the url changes. */
export default function MiniWave({ url, height = 56, label = 'Play audio' }: { url: string | null; height?: number; label?: string }) {
  const box = useRef<HTMLDivElement>(null)
  const ws = useRef<WaveSurfer | null>(null)
  const [playing, setPlaying] = useState(false)
  const [ready, setReady] = useState(false)
  useEffect(() => {
    if (!url || !box.current) return
    const cs = getComputedStyle(document.documentElement)
    const w = WaveSurfer.create({
      container: box.current,
      url,
      height,
      waveColor: cs.getPropertyValue('--kt-s5').trim() || '#2b3563',
      progressColor: cs.getPropertyValue('--kt-accent').trim() || '#5b6cff',
      cursorColor: cs.getPropertyValue('--kt-accent-soft').trim() || '#8793ff',
      barWidth: 2,
      barGap: 1,
      barRadius: 2,
      normalize: true,
    })
    ws.current = w
    setReady(false)
    setPlaying(false)
    w.on('ready', () => setReady(true))
    w.on('play', () => setPlaying(true))
    w.on('pause', () => setPlaying(false))
    w.on('finish', () => setPlaying(false))
    w.on('error', () => setReady(false))
    return () => {
      ws.current = null
      try {
        w.destroy()
      } catch {
        /* a load was still in flight */
      }
    }
  }, [url, height])
  if (!url) return <div className="grid h-14 place-items-center rounded-r2 bg-s2 text-sm text-muted">No audio for this line yet.</div>
  return (
    <div className="flex items-center gap-2">
      <Button icon variant="primary" aria-label={playing ? 'Pause' : label} disabled={!ready} onClick={() => ws.current?.playPause()}>
        {playing ? <Pause size={16} /> : <Play size={16} />}
      </Button>
      <div ref={box} className="min-w-0 flex-1" aria-hidden />
    </div>
  )
}
