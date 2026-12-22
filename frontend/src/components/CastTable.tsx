import { useState } from 'react'
import { Download } from 'lucide-react'
import { api } from '../lib/api'
import { serviceLabel } from '../lib/brand'
import { useFetch } from '../lib/hooks'
import type { Page, Project, Segment, Speaker } from '../lib/types'
import { Button, Empty, Skeleton } from './ui'
import VoicePicker, { usePreviewPlayer } from './VoicePicker'
import { toast } from '../state/ui'
import { useAuth } from '../state/auth'
import { tone } from '../lib/tone'
import { Play, Square } from 'lucide-react'

/** Who speaks with which voice, per project and language: swap and preview on the speaker's own line. */
export default function CastTable({ projectId }: { projectId: string }) {
  const { isStaff } = useAuth()
  const { data: project } = useFetch<Project>(`/projects/${projectId}`)
  const { data: sp, reload } = useFetch<{ items: Speaker[] }>(`/projects/${projectId}/speakers`)
  const { data: segs } = useFetch<Page<Segment>>(`/projects/${projectId}/segments`, { page_size: 5000 })
  const [swap, setSwap] = useState<Speaker | null>(null)
  const pv = usePreviewPlayer()
  if (!sp || !project) return <Skeleton className="h-40" />
  if (!sp.items.length) return <Empty title="No speakers yet">The cast appears after transcription.</Empty>
  const lineOf = (s: Speaker) => segs?.items.find((x) => x.speaker_id === s.id && x.translation)
  const count = (s: Speaker) => segs?.items.filter((x) => x.speaker_id === s.id).length ?? 0
  const csv = () => {
    const rows = [['Speaker', 'Gender', 'Age', 'Voice', 'Voice engine', 'Source', 'Consent', 'Lines'], ...sp.items.map((s) => [s.name, s.gender, s.age, s.voice?.name ?? '', serviceLabel(s.voice?.provider), s.voice?.source ?? '', s.consent ? 'yes' : '', String(count(s))])]
    const url = URL.createObjectURL(new Blob([rows.map((r) => r.map((c) => `"${c.replace(/"/g, '""')}"`).join(',')).join('\n')], { type: 'text/csv' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `${project.name}-cast.csv`
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return (
    <>
      <div className="mb-3 flex items-center justify-between">
        <span className="text-muted">
          Dub language: <strong>{project.dub_lang}</strong>
        </span>
        <Button size="sm" onClick={csv}>
          <Download size={13} /> Download CSV
        </Button>
      </div>
      <div className="kt-card overflow-x-auto">
        <table className="w-full border-collapse text-left">
          <thead>
            <tr className="border-b border-s4 text-xs text-muted">
              <th className="p-3">Speaker</th>
              <th className="p-3">Gender / age</th>
              <th className="p-3">Voice</th>
              <th className="p-3">Consent</th>
              <th className="p-3">Lines</th>
              <th className="p-3" />
            </tr>
          </thead>
          <tbody>
            {sp.items.map((s) => {
              const line = lineOf(s)
              return (
                <tr key={s.id} className="border-b border-s3">
                  <td className="p-3">
                    <span className="mr-2 inline-block size-2.5 rounded-full" style={{ background: tone(s.color) }} aria-hidden />
                    {s.name}
                  </td>
                  <td className="p-3 text-muted">{[s.gender, s.age].filter(Boolean).join(', ') || 'not set'}</td>
                  <td className="p-3">
                    {s.voice ? (
                      <>
                        {s.voice.name} <span className="kt-badge">{s.voice.source === 'clone' ? 'our clone' : 'library'}</span>
                      </>
                    ) : (
                      <span className="text-warn">none</span>
                    )}
                  </td>
                  <td className="p-3">{s.voice?.source === 'clone' ? (s.consent ? <span className="kt-badge ok">on file</span> : <span className="kt-badge bad">missing</span>) : <span className="text-faint">not needed</span>}</td>
                  <td className="p-3">{count(s)}</td>
                  <td className="p-3">
                    <div className="flex gap-1.5">
                      <Button
                        size="sm"
                        icon
                        aria-label={`Preview ${s.name}'s voice on their own line`}
                        disabled={!s.voice_id || !line}
                        busy={pv.loading === s.id}
                        onClick={() => pv.play(s.id, async () => (await api.post<{ url: string }>(`/voices/${s.voice_id}/preview`, { segment_id: line!.id, language: project.dub_lang })).url)}
                      >
                        {pv.playing === s.id ? <Square size={12} /> : <Play size={12} />}
                      </Button>
                      {isStaff && (
                        <Button size="sm" onClick={() => setSwap(s)}>
                          Swap voice
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {swap && (
        <VoicePicker
          title={`Voice for ${swap.name}`}
          language={project.dub_lang}
          segmentId={lineOf(swap)?.id}
          current={swap.voice_id}
          onClose={() => setSwap(null)}
          onPick={async (v) => {
            const r = await api.patch(`/projects/${projectId}/speakers/${swap.id}`, { voice_id: v.id }).catch(() => null)
            if (r) {
              toast.success('Voice changed. Lines for this speaker need regenerating.')
              setSwap(null)
              reload()
            }
          }}
        />
      )}
    </>
  )
}
