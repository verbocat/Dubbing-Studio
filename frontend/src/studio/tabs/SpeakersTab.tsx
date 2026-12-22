import { useState } from 'react'
import { Check, GitMerge, Mic2, Sparkles, Split, UserRoundPen } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import { tone } from '../../lib/tone'
import type { ContentProfile, Speaker } from '../../lib/types'
import { Button, Empty, Modal } from '../../components/ui'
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
  const content = useSel(ctl.store, (s) => (s.project?.settings?.content_profile ?? null) as ContentProfile | null)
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
  const [picking, setPicking] = useState(false)
  const [using, setUsing] = useState<string | null>(null)
  /** Which speakers "Pick best voices automatically" works on (null: the question is closed). */
  const [choose, setChoose] = useState<Set<string> | null>(null)
  type Proposed = { items: { id: string; voice: { name: string } | null; speaker?: Speaker }[] }
  const propose = (body: Record<string, unknown>) =>
    api
      .post<Proposed>(`/projects/${ctl.pid}/speakers/auto-voices`, { propose: true, ...body })
      .catch(() => null)
  /** Step 1: the user ticks the speakers whose voice they want to change. */
  const autoPick = () => setChoose(new Set(speakers.filter((s) => !s.voice_locked).map((s) => s.id)))
  /** Step 2: suggest the best voice for each ticked speaker. Where the best is the voice they already have, offer different ones. */
  const runPick = async (ids: string[]) => {
    setChoose(null)
    if (!ids.length) return
    setPicking(true)
    let r = await propose({ redetect: true, speaker_ids: ids }).finally(() => setPicking(false))
    if (!r) return
    await ctl.reloadSpeakers()
    await ctl.reloadProject()
    const same = r.items.filter((x) => !x.voice || x.speaker?.voice_proposal?.same_as_current)
    if (same.length) {
      const names = same.map((x) => x.speaker?.name ?? speakers.find((s) => s.id === x.id)?.name ?? 'a speaker').join(', ')
      const again = await confirm({
        title: `Do you want different voices for ${names}?`,
        body: `The voice ${same.length === 1 ? names + ' has' : 'these speakers have'} now is already the best match the app found for ${same.length === 1 ? 'their' : 'each'} profile. Choose Yes to get the next best different voice that still fits ${same.length === 1 ? 'the' : 'each'} profile. Nothing changes until you press 'Use this voice'.`,
        confirmLabel: 'Yes, find different voices',
      })
      if (again) {
        setPicking(true)
        const r2 = await propose({ speaker_ids: same.map((x) => x.id), different: true }).finally(() => setPicking(false))
        if (r2) {
          const none = r2.items.filter((x) => !x.voice).map((x) => x.speaker?.name ?? speakers.find((s) => s.id === x.id)?.name).filter(Boolean)
          if (none.length) toast.warn(`No other fitting voice was found for ${none.join(', ')}. Try Change voice to browse the voice library.`)
          const byId = new Map(r2.items.map((x) => [x.id, x]))
          r = { items: r.items.map((x) => byId.get(x.id) ?? x) }
          await ctl.reloadSpeakers()
        }
      }
    }
    const fresh = r.items.filter((x) => x.speaker?.voice_proposal && !x.speaker.voice_proposal.same_as_current).length
    toast.success(fresh ? `New voice suggested for ${fresh} ${fresh === 1 ? 'speaker' : 'speakers'}. Listen with Change voice if you like, then press 'Use this voice' to switch and make their lines again.` : 'No new voice suggested.')
  }
  /** Switch a speaker to the suggested voice and make all their lines again (asks first: this uses voice credits). */
  const useSuggested = async (s: Speaker) => {
    const p = s.voice_proposal
    if (!p) return
    const est = await ctl.post<{ lines: number; est_usd: number }>(`/speakers/${s.id}/apply-voice`, { dry_run: true })
    if (!est) return
    if (!est.lines) return void toast.info(`All of ${s.name}'s lines already play ${p.voice.name}.`)
    const ok = await confirm(
      p.same_as_current
        ? {
            title: `Make ${s.name}'s lines in ${p.voice.name}?`,
            body: `${est.lines} of ${s.name}'s lines still play an older voice. They are made again now in ${p.voice.name} (about $${est.est_usd.toFixed(2)} of voice credit). Undo brings the old audio back.`,
            confirmLabel: `Make ${est.lines} lines`,
          }
        : {
            title: `Use ${p.voice.name} for ${s.name}?`,
            body: `All ${est.lines} of ${s.name}'s lines get this voice and are made again now (about $${est.est_usd.toFixed(2)} of voice credit). Lines that had their own voice use this one too. Undo brings the old audio back.`,
            confirmLabel: `Use it and make ${est.lines} lines`,
          },
    )
    if (!ok) return
    setUsing(s.id)
    const r = await ctl.applySpeakerVoice(s.id, { regenerate: true }).finally(() => setUsing(null))
    if (r) toast.success(r.count ? `${s.name} now uses ${p.voice.name}. Making ${r.count} lines again.` : `${s.name} now uses ${p.voice.name}.`)
  }
  /** The user knows best: set gender or age by hand, then choose a voice that fits and offer to write the lines again. */
  const setWho = async (s: Speaker, patch: { gender?: string; age?: string }) => {
    const r = await api.patch(`/projects/${ctl.pid}/speakers/${s.id}`, patch).catch(() => null)
    if (!r) return
    const cast = await api.post<{ items: { voice: { name: string } | null }[]; stale: number }>(`/projects/${ctl.pid}/speakers/auto-voices`, { speaker_ids: [s.id] }).catch(() => null)
    await ctl.reloadSpeakers()
    ctl.refreshSegments()
    toast.success(cast?.items[0]?.voice ? `Saved. The voice is now ${cast.items[0].voice.name}. Regenerate this speaker's lines to hear it.` : 'Saved.')
  }
  const retranslate = async (s: Speaker) => {
    const ok = await confirm({
      title: `Write ${s.name}'s lines again?`,
      body: `Their translated lines are replaced with new ones that use the right gender, then their voices are made again. Any edits you made to those lines are lost. This uses the paid services a little.`,
      confirmLabel: 'Write again',
      danger: true,
    })
    if (!ok) return
    const r = await api.post<{ job_id: string }>(`/projects/${ctl.pid}/speakers/${s.id}/retranslate`).catch(() => null)
    if (r) {
      ctl.set((x) => ({ jobsRunning: x.jobsRunning + 1 }))
      toast.success('Started. The lines are being written again.')
      ctl.refreshSegments() // their lines show 'translating' while the job runs
      await ctl.reloadSpeakers()
    }
  }
  /** Change voice: the new voice is given to all the speaker's lines, then they can be made again right away. */
  const setVoice = async (s: Speaker, v: { id: string; name: string }) => {
    const r = await ctl.applySpeakerVoice(s.id, { voiceId: v.id, regenerate: false })
    if (!r) return
    setPick(null)
    const est = await ctl.post<{ lines: number; est_usd: number }>(`/speakers/${s.id}/apply-voice`, { voice_id: v.id, dry_run: true })
    if (!est?.lines) return void toast.success(`${s.name} now uses ${v.name}.`)
    const now = await confirm({
      title: `${s.name} now uses ${v.name}. Make their lines again now?`,
      body: `Their ${est.lines} lines still play the old voice until they are made again (about $${est.est_usd.toFixed(2)} of voice credit). Cancel to do it later from Batch, then Regenerate.`,
      confirmLabel: `Make ${est.lines} lines now`,
    })
    if (!now) return void toast.info(`${s.name} now uses ${v.name}. Their lines show 'audio out of date' until you regenerate them.`)
    const g = await ctl.applySpeakerVoice(s.id, { voiceId: v.id, regenerate: true })
    if (g) toast.success(`Making ${g.count} lines again with ${v.name}.`)
  }

  if (!speakers.length) return <Empty title="No speakers yet">Speakers appear after transcription.</Empty>
  return (
    <div className="p-3">
      <div className="kt-card mb-3 p-3">
        <strong>
          {speakers.length} {speakers.length === 1 ? 'speaker' : 'speakers'} found in this video
        </strong>
        <p className="mb-2 mt-1 text-xs text-muted">The app first works out what kind of video this is and who it is for, then builds each speaker's profile (gender, age, role, tone and the voice the dub needs) from their voice, the picture and the script. Each speaker gets a native voice for the dub language that suits both.</p>
        {content && !content.unknown && (
          <div className="mb-2 rounded-md border border-s3 p-2 text-xs" aria-label="What this video is">
            <div className="mb-1 flex flex-wrap gap-1">
              {content.content_type && <span className="kt-badge info">{content.content_type.replace(/_/g, ' ')}</span>}
              {content.animated && <span className="kt-badge">animated</span>}
              {content.audience && <span className="kt-badge">for {content.audience}</span>}
              {content.genre && <span className="kt-badge">{content.genre.replace(/_/g, ' ')}</span>}
            </div>
            {content.voice_direction && <div>Voice direction: {content.voice_direction}</div>}
            {!!content.avoid?.length && <div className="text-muted">Avoid: {content.avoid.join(', ')}</div>}
          </div>
        )}
        {isStaff && (
          <Button size="sm" variant="primary" busy={picking} disabled={picking} onClick={autoPick}>
            <Sparkles size={13} /> Pick best voices automatically
          </Button>
        )}
      </div>
      <ul className="m-0 list-none space-y-3 p-0">
        {speakers.map((s) => (
          <li key={s.id} className="kt-card p-3">
            <div className="mb-2 flex items-center gap-2">
              <span className="size-3 rounded-full" style={{ background: tone(s.color) }} aria-hidden />
              <strong className="flex-1">{s.name}</strong>
              <span className="text-xs text-muted">{ctl.s.segments.filter((x) => x.speaker_id === s.id).length} lines</span>
            </div>
            {s.profile?.needs_confirmation && !s.profile?.checks?.length && (
              <div role="alert" className="mb-2 rounded-md border border-warn/60 bg-warn/10 p-2 text-xs">
                <strong>Please check {s.name}'s gender and age.</strong> {s.gender ? 'The app is not sure.' : 'The app could not tell.'} A wrong choice gives the wrong voice and the wrong grammar in the dub.
              </div>
            )}
            {!!s.profile?.checks?.length && (
              <div role="alert" className="mb-2 rounded-md border border-warn/60 bg-warn/10 p-2 text-xs">
                <strong>Please check {s.name}.</strong>
                <ul className="mb-0 mt-1 list-disc pl-4">
                  {s.profile.checks.map((c, i) => <li key={i}>{c}</li>)}
                </ul>
                {isStaff && <div className="mt-1 text-muted">Setting the gender and age below by hand clears this.</div>}
              </div>
            )}
            {isStaff ? (
              <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
                <label className="flex items-center gap-1">
                  Gender
                  <select className="kt-select !min-h-[26px] !w-auto !py-0 text-xs" value={s.gender || ''} onChange={(e) => void setWho(s, { gender: e.target.value })}>
                    <option value="">Not sure</option>
                    <option value="male">Male</option>
                    <option value="female">Female</option>
                  </select>
                </label>
                <label className="flex items-center gap-1">
                  Age
                  <select className="kt-select !min-h-[26px] !w-auto !py-0 text-xs" value={s.age || ''} onChange={(e) => void setWho(s, { age: e.target.value })}>
                    <option value="">Not sure</option>
                    <option value="child">Child</option>
                    <option value="young">Young</option>
                    <option value="adult">Adult</option>
                    <option value="senior">Senior</option>
                  </select>
                </label>
                {s.notes && <span className="kt-badge">{s.notes}</span>}
              </div>
            ) : (
              (s.gender || s.age || s.notes) && (
                <div className="mb-1 flex flex-wrap gap-1 text-xs">
                  {s.gender && <span className="kt-badge">{s.gender}</span>}
                  {s.age && <span className="kt-badge">{s.age}</span>}
                  {s.notes && <span className="kt-badge">{s.notes}</span>}
                </div>
              )
            )}
            {(s.profile?.profession || s.profile?.voice_style || s.profile?.role) && (
              <div className="mb-1 flex flex-wrap gap-1 text-xs">
                {s.profile?.profession && <span className="kt-badge info">{s.profile.profession}</span>}
                {s.profile?.role && <span className="kt-badge">{s.profile.role}</span>}
                {s.profile?.voice_style && <span className="kt-badge">dub voice: {s.profile.voice_style}</span>}
              </div>
            )}
            {s.profile?.casting_brief && <div className="mb-1 text-xs">Ideal voice: {s.profile.casting_brief}</div>}
            {s.profile?.evidence && <div className="mb-1 text-xs text-muted">Judged from: {s.profile.evidence}</div>}
            {s.retranslate_needed && isStaff && (
              <div role="status" className="mb-2 rounded-md border border-accent bg-s3 p-2 text-xs">
                {s.name}'s lines were written for a different gender.{' '}
                <button className="kt-btn sm ml-1" onClick={() => void retranslate(s)}>
                  Write their lines again
                </button>
              </div>
            )}
            <div className="mb-2 text-sm">
              Voice: {s.voice ? <strong>{s.voice.name}</strong> : <span className="text-warn">none assigned</span>} {s.voice && <span className={`kt-badge ${s.voice.source === 'clone' ? 'info' : ''}`}>{s.voice.source === 'clone' ? 'our clone' : 'library'}</span>}
              {s.voice?.source === 'clone' && s.consent === false && <span className="kt-badge bad ml-1">no consent on file</span>}
            </div>
            {s.voice_match?.auto && s.voice_match.reasons.length > 0 && <div className="mb-2 text-xs text-muted">Chosen because: {s.voice_match.reasons.join(', ')}.</div>}
            {s.voice_proposal && (
              <div role="status" aria-label={`Suggested voice for ${s.name}`} className="mb-2 rounded-md border border-accent bg-s3 p-2 text-xs">
                {s.voice_proposal.same_as_current ? (
                  s.voice_proposal.lines_need_audio ? (
                    <span>
                      The best voice found is <strong>{s.voice_proposal.voice.name}</strong>, which {s.name} already has, but {s.voice_proposal.lines_need_audio} of their lines still play an older voice. Press <strong>Use this voice</strong> to make them in {s.voice_proposal.voice.name}.
                    </span>
                  ) : (
                    <span>
                      <Check size={12} className="inline" /> The best voice found is the one {s.name} already uses, and all their lines play it.
                    </span>
                  )
                ) : (
                  <>
                    <div className="mb-1 text-sm">
                      Suggested voice: <strong>{s.voice_proposal.voice.name}</strong>
                    </div>
                    {s.voice_proposal.reasons.length > 0 && <div className="text-muted">Why: {s.voice_proposal.reasons.join(', ')}.</div>}
                  </>
                )}
              </div>
            )}
            {isStaff && (
              <div className="flex flex-wrap gap-1.5">
                <Button
                  size="sm"
                  variant="primary"
                  busy={using === s.id}
                  disabled={!s.voice_proposal || (s.voice_proposal.same_as_current && !s.voice_proposal.lines_need_audio) || !!using}
                  title={!s.voice_proposal ? "Press 'Pick best voices automatically' first" : s.voice_proposal.same_as_current && !s.voice_proposal.lines_need_audio ? 'All lines already play the best voice' : undefined}
                  onClick={() => void useSuggested(s)}
                >
                  <Check size={13} /> Use this voice
                </Button>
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
      {choose && (
        <Modal
          title="Which speakers should get a new voice?"
          onClose={() => setChoose(null)}
          width={460}
          footer={
            <div className="flex justify-end gap-2">
              <Button onClick={() => setChoose(null)}>Cancel</Button>
              <Button variant="primary" disabled={!choose.size} onClick={() => void runPick([...choose])}>
                <Sparkles size={13} /> Find voices
              </Button>
            </div>
          }
        >
          <p className="mt-0 text-xs text-muted">The app listens to the ticked speakers again, reads the script, and suggests the voice that best fits each profile. Nothing changes until you press 'Use this voice'. This uses the AI helper a little (a fraction of a cent).</p>
          <ul className="m-0 list-none space-y-1 p-0">
            {speakers.map((s) => (
              <li key={s.id}>
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    disabled={s.voice_locked}
                    checked={choose.has(s.id)}
                    onChange={(e) => {
                      const next = new Set(choose)
                      if (e.target.checked) next.add(s.id)
                      else next.delete(s.id)
                      setChoose(next)
                    }}
                  />
                  <span className="size-2.5 rounded-full" style={{ background: tone(s.color) }} aria-hidden />
                  <strong>{s.name}</strong>
                  <span className="text-xs text-muted">{s.voice ? `now: ${s.voice.name}` : 'no voice yet'}{s.voice_locked ? ' (locked)' : ''}</span>
                </label>
              </li>
            ))}
          </ul>
        </Modal>
      )}
      {pick && <VoicePicker title={`Voice for ${pick.name}`} language={lang} segmentId={ownLine(pick)} current={pick.voice_id} speaker={pick} onClose={() => setPick(null)} onPick={(v) => setVoice(pick, v)} />}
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
