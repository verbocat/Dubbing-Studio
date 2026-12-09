import { useState } from 'react'
import { GitMerge, Mic2, Split, UserRoundPen } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import type { Speaker } from '../../lib/types'
import { Button, Empty } from '../../components/ui'
import VoicePicker from '../../components/VoicePicker'
import CloneWizard from '../../components/CloneWizard'
import { confirm, promptText, toast } from '../../state/ui'
import { useAuth } from '../../state/auth'
import { useStudio } from '../store'
import { loadMyVoices } from '../bits'

export default function SpeakersTab() {
  const ctl = useStudio()
  const { isStaff } = useAuth()
  const speakers = useSel(ctl.store, (s) => s.speakers)
  const lang = useSel(ctl.store, (s) => s.project?.dub_lang ?? 'hi')
  const [pick, setPick] = useState<Speaker | null>(null)
  const [clone, setClone] = useState<Speaker | null>(null)
  const ownLine = (s: Speaker) => ctl.s.segments.find((x) => x.speaker_id === s.id && x.translation)?.id

  const rename = async (s: Speaker) => {
    const name = await promptText({ title: 'Rename speaker', confirmLabel: 'Save', input: { label: 'Name', initial: s.name, required: true } })
    if (!name) return
    await api.patch(`/projects/${ctl.pid}/speakers/${s.id}`, { name }).catch(() => null)
    await ctl.reloadSpeakers()
    ctl.refreshSegments()
  }
  const merge = async (keep: Speaker) => {
    const others = speakers.filter((x) => x.id !== keep.id)
    const name = await promptText({ title: `Merge into ${keep.name}`, body: `Type the exact name of the speaker to merge into ${keep.name}: ${others.map((o) => o.name).join(', ')}.`, confirmLabel: 'Merge', input: { label: 'Speaker to absorb' } })
    const drop = others.find((o) => o.name === name?.trim())
    if (!drop) return name !== null ? toast.warn('No speaker has that name.') : undefined
    if (!(await confirm({ title: `Merge ${drop.name} into ${keep.name}?`, body: 'All lines move to the kept speaker and their voice must be regenerated.', confirmLabel: 'Merge', danger: true }))) return
    const r = await ctl.post(`/speakers/merge`, { keep: keep.id, drop: drop.id })
    if (r) {
      await ctl.reloadSpeakers()
      ctl.refreshSegments()
    }
  }
  const split = async (s: Speaker) => {
    const ids = ctl.selectedSegs().filter((x) => x.speaker_id === s.id).map((x) => x.id)
    if (!ids.length) return toast.info(`Select the lines of ${s.name} that belong to a new speaker, then press Split.`)
    const r = await ctl.post(`/speakers/split`, { speaker_id: s.id, segment_ids: ids })
    if (r) {
      toast.success('New speaker created with the selected lines.')
      await ctl.reloadSpeakers()
      ctl.refreshSegments()
    }
  }
  const setVoice = async (s: Speaker, voiceId: string) => {
    const r = await api.patch(`/projects/${ctl.pid}/speakers/${s.id}`, { voice_id: voiceId }).catch(() => null)
    if (r) {
      await ctl.reloadSpeakers()
      ctl.refreshSegments()
      toast.success('Voice changed. Lines for this speaker need regenerating.')
      setPick(null)
    }
  }

  if (!speakers.length) return <Empty title="No speakers yet">Speakers appear after transcription.</Empty>
  return (
    <div className="p-3">
      <ul className="m-0 list-none space-y-3 p-0">
        {speakers.map((s) => (
          <li key={s.id} className="kt-card p-3">
            <div className="mb-2 flex items-center gap-2">
              <span className="size-3 rounded-full" style={{ background: s.color }} aria-hidden />
              <strong className="flex-1">{s.name}</strong>
              <span className="text-xs text-muted">{ctl.s.segments.filter((x) => x.speaker_id === s.id).length} lines</span>
            </div>
            <div className="mb-2 text-sm">
              Voice: {s.voice ? <strong>{s.voice.name}</strong> : <span className="text-warn">none assigned</span>} {s.voice && <span className={`kt-badge ${s.voice.source === 'clone' ? 'info' : ''}`}>{s.voice.source === 'clone' ? 'our clone' : 'library'}</span>}
              {s.voice?.source === 'clone' && s.consent === false && <span className="kt-badge bad ml-1">no consent on file</span>}
            </div>
            {isStaff && (
              <div className="flex flex-wrap gap-1.5">
                <Button size="sm" onClick={() => setPick(s)}>
                  <Mic2 size={13} /> Change voice
                </Button>
                <Button size="sm" onClick={() => setClone(s)}>
                  Clone this voice
                </Button>
                <Button size="sm" variant="ghost" onClick={() => rename(s)}>
                  <UserRoundPen size={13} /> Rename
                </Button>
                <Button size="sm" variant="ghost" disabled={speakers.length < 2} onClick={() => merge(s)}>
                  <GitMerge size={13} /> Merge
                </Button>
                <Button size="sm" variant="ghost" onClick={() => split(s)}>
                  <Split size={13} /> Split selected
                </Button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {pick && <VoicePicker title={`Voice for ${pick.name}`} language={lang} segmentId={ownLine(pick)} current={pick.voice_id} onClose={() => setPick(null)} onPick={(v) => setVoice(pick, v.id)} />}
      {clone && (
        <CloneWizard
          target={{ kind: 'speaker', projectId: ctl.pid, speaker: clone }}
          onClose={() => setClone(null)}
          onDone={async () => {
            await loadMyVoices(true)
            await ctl.reloadSpeakers()
            ctl.refreshSegments()
          }}
        />
      )}
    </div>
  )
}
