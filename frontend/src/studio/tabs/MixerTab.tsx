import { useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { api } from '../../lib/api'
import { useSel } from '../../lib/store'
import type { Track } from '../../lib/types'
import { Button, Field } from '../../components/ui'
import { QC_PROFILES } from '../../pages/NewProject'
import { confirm, promptText, toast } from '../../state/ui'
import { useAuth } from '../../state/auth'
import { useStudio } from '../store'
import { useEngine } from '../ctx'
import { Section, num } from '../bits'

const TYPES = ['main_character', 'supporting', 'background_voices', 'narration', 'effects', 'custom']

function TrackStrip({ t }: { t: Track }) {
  const ctl = useStudio()
  const engine = useEngine()
  const { isStaff } = useAuth()
  const [gain, setGain] = useState(t.gain_db)
  const [pan, setPan] = useState(t.pan)
  const patch = async (b: Partial<Track>) => {
    const r = await api.patch<Track>(`/projects/${ctl.pid}/tracks/${t.id}`, b).catch(() => null)
    if (r) {
      await ctl.reloadTracks()
      engine.applyTracks(ctl.s.tracks)
    }
  }
  return (
    <li className="kt-card p-2">
      <div className="mb-1 flex items-center gap-2">
        <span className="size-2.5 rounded-full" style={{ background: t.color }} aria-hidden />
        <strong className="flex-1 truncate">{t.name}</strong>
        <span className="text-xs text-faint">
          {t.type.replace(/_/g, ' ')}, {t.segments} lines
        </span>
      </div>
      <div className="grid grid-cols-[auto_1fr_auto] items-center gap-x-2 gap-y-1 text-xs">
        <label htmlFor={`g-${t.id}`}>Gain</label>
        <input id={`g-${t.id}`} type="range" min="-30" max="12" step="0.5" value={gain} onChange={(e) => setGain(num(e.target.value, 0))} onPointerUp={() => patch({ gain_db: gain })} onKeyUp={() => patch({ gain_db: gain })} />
        <span className="mono w-14 text-right">{gain.toFixed(1)} dB</span>
        <label htmlFor={`p-${t.id}`}>Pan</label>
        <input id={`p-${t.id}`} type="range" min="-1" max="1" step="0.05" value={pan} onChange={(e) => setPan(num(e.target.value, 0))} onPointerUp={() => patch({ pan })} onKeyUp={() => patch({ pan })} />
        <span className="mono w-14 text-right">{pan.toFixed(2)}</span>
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        <Button size="sm" aria-pressed={t.mute} onClick={() => patch({ mute: !t.mute })}>
          Mute
        </Button>
        <Button size="sm" aria-pressed={t.solo} onClick={() => patch({ solo: !t.solo })}>
          Solo
        </Button>
        {isStaff && (
          <>
            <Button size="sm" aria-pressed={t.locked} onClick={() => patch({ locked: !t.locked })}>
              Lock
            </Button>
            <label className="flex items-center gap-1 text-xs">
              <input type="checkbox" checked={t.ducks_background} onChange={(e) => patch({ ducks_background: e.target.checked })} /> Ducks music
            </label>
            <Button
              size="sm"
              variant="ghost"
              aria-label={`Delete track ${t.name}`}
              onClick={async () => {
                if (!(await confirm({ title: `Delete track "${t.name}"?`, body: 'Its lines move to another main track.', confirmLabel: 'Delete', danger: true }))) return
                const r = await api.del(`/projects/${ctl.pid}/tracks/${t.id}`).catch(() => null)
                if (r) {
                  await ctl.reloadTracks()
                  ctl.refreshSegments()
                }
              }}
            >
              <Trash2 size={13} />
            </Button>
          </>
        )}
      </div>
    </li>
  )
}

export default function MixerTab() {
  const ctl = useStudio()
  const { isStaff } = useAuth()
  const tracks = useSel(ctl.store, (s) => s.tracks)
  const project = useSel(ctl.store, (s) => s.project)
  const mix = (project?.settings?.mix ?? {}) as { duck_db?: number; bed_gain_db?: number }
  const [duck, setDuck] = useState(mix.duck_db ?? 12)
  const [bed, setBed] = useState(mix.bed_gain_db ?? 0)
  const [busy, setBusy] = useState(false)
  const profile = (project?.settings?.qc_profile as string) ?? 'web'

  const saveSettings = async (settings: Record<string, unknown>) => {
    const p = await api.patch(`/projects/${ctl.pid}`, { settings }).catch(() => null)
    if (p) await ctl.reloadProject()
  }
  const remix = async () => {
    setBusy(true)
    const r = await api.post(`/projects/${ctl.pid}/stems`).catch(() => null)
    setBusy(false)
    if (r) toast.success('Re-mixing with the current settings. The final mix and stems update when it finishes.')
  }
  const addTrack = async () => {
    const name = await promptText({ title: 'New track', confirmLabel: 'Add', input: { label: 'Track name', required: true } })
    if (!name) return
    await api.post(`/projects/${ctl.pid}/tracks`, { name, type: 'supporting' }).catch(() => null)
    await ctl.reloadTracks()
  }

  return (
    <div>
      <Section title="Tracks" aside={isStaff && <Button size="sm" onClick={addTrack}><Plus size={13} /> Add track</Button>}>
        <ul className="m-0 list-none space-y-2 p-0">
          {tracks.map((t) => (
            <TrackStrip key={`${t.id}:${t.gain_db}:${t.pan}:${t.mute}:${t.solo}`} t={t} />
          ))}
        </ul>
        {isStaff && (
          <p className="mb-0 mt-2 text-xs text-faint">
            Track types: {TYPES.map((t) => t.replace(/_/g, ' ')).join(', ')}. Change a line's track in the Segment tab.
          </p>
        )}
      </Section>
      <Section title="Master">
        <Field label={`Music ducking under speech: ${duck} dB`} htmlFor="duck">
          <input id="duck" type="range" min="0" max="24" step="1" className="w-full" value={duck} disabled={!isStaff} onChange={(e) => setDuck(num(e.target.value, 12))} onPointerUp={() => saveSettings({ mix: { ...mix, duck_db: duck } })} onKeyUp={() => saveSettings({ mix: { ...mix, duck_db: duck } })} />
        </Field>
        <Field label={`Background bed level: ${bed} dB`} htmlFor="bed">
          <input id="bed" type="range" min="-24" max="12" step="1" className="w-full" value={bed} disabled={!isStaff} onChange={(e) => setBed(num(e.target.value, 0))} onPointerUp={() => saveSettings({ mix: { ...mix, bed_gain_db: bed } })} onKeyUp={() => saveSettings({ mix: { ...mix, bed_gain_db: bed } })} />
        </Field>
        <Field label="Loudness profile" htmlFor="prof" hint={QC_PROFILES.find((p) => p.id === profile)?.hint}>
          <select id="prof" className="kt-select" value={profile} disabled={!isStaff} onChange={(e) => saveSettings({ qc_profile: e.target.value })}>
            {QC_PROFILES.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </Field>
        {isStaff && (
          <Button variant="primary" busy={busy} onClick={remix}>
            Apply and re-mix
          </Button>
        )}
      </Section>
    </div>
  )
}
