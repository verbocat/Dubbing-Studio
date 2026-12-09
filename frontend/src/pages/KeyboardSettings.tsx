import { useEffect, useRef, useState } from 'react'
import { Download, RotateCcw, Upload } from 'lucide-react'
import { Button, Kbd } from '../components/ui'
import { GROUPS, BY_ID, SHORTCUTS, comboFromEvent, findConflicts, formatCombo } from '../keyboard/shortcuts'
import { PRESETS, bind, effectiveKeymap, exportKeymap, importKeymap, resetAction, resetAll, setPreset, setSingleKeys, useKeymap, type PresetName } from '../keyboard/keymap'
import { confirm, toast } from '../state/ui'

export default function KeyboardSettings() {
  const st = useKeymap()
  const map = effectiveKeymap(st)
  const [q, setQ] = useState('')
  const [capturing, setCapturing] = useState<{ id: string; add: boolean } | null>(null)
  const file = useRef<HTMLInputElement>(null)
  const conflicts = findConflicts(map)

  // while capturing, swallow every key so nothing else reacts
  useEffect(() => {
    if (!capturing) return
    const h = async (e: KeyboardEvent) => {
      e.preventDefault()
      e.stopPropagation()
      const combo = comboFromEvent(e)
      if (!combo) return
      const { id, add } = capturing
      setCapturing(null)
      if (combo === 'Esc') return
      const keys = add ? [...(map[id] ?? []), combo] : [combo]
      const r = bind(id, keys)
      if (!r.ok && r.conflictWith) {
        const names = r.conflictWith.map((x) => BY_ID[x].description).join(', ')
        if (await confirm({ title: 'That key is already used', body: `${formatCombo(combo)} is assigned to: ${names}. Take it over? The other action loses this key.`, confirmLabel: 'Take over' })) bind(id, keys, true)
      }
    }
    window.addEventListener('keydown', h, true)
    return () => {
      window.removeEventListener('keydown', h, true)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capturing])

  const exportIt = () => {
    const url = URL.createObjectURL(new Blob([exportKeymap()], { type: 'application/json' }))
    const a = document.createElement('a')
    a.href = url
    a.download = 'noun-keymap.json'
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  const importIt = async (f: File) => {
    const r = importKeymap(await f.text())
    if (r.ok) toast.success(r.message)
    else toast.error(r.message)
  }
  const t = q.trim().toLowerCase()

  return (
    <div className="mx-auto max-w-4xl p-4 sm:p-6">
      <h1 className="mt-0 font-display text-2xl font-semibold">Keyboard shortcuts</h1>
      <p className="text-muted">Pick a preset from the editor you know, then change any key. Your keymap is saved to your account and also kept on this device.</p>

      <div className="kt-card mb-4 p-4">
        <div className="mb-3 flex flex-wrap items-center gap-2" role="group" aria-label="Presets">
          {(Object.keys(PRESETS) as PresetName[]).map((p) => (
            <Button key={p} aria-pressed={st.preset === p && Object.keys(st.overrides).length === 0} onClick={() => setPreset(p)}>
              {PRESETS[p].label}
            </Button>
          ))}
        </div>
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" checked={st.singleKeys} onChange={(e) => setSingleKeys(e.target.checked)} />
          <span>
            Single-key shortcuts
            <span className="block text-xs text-muted">Turn this off if a screen reader uses letters or arrows. Shortcuts with Ctrl, Cmd or Alt keep working.</span>
          </span>
        </label>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button onClick={exportIt}>
            <Download size={14} /> Export keymap
          </Button>
          <input ref={file} type="file" accept="application/json" className="hidden" onChange={(e) => e.target.files?.[0] && importIt(e.target.files[0])} />
          <Button onClick={() => file.current?.click()}>
            <Upload size={14} /> Import keymap
          </Button>
          <Button variant="danger" onClick={() => resetAll()}>
            <RotateCcw size={14} /> Reset everything
          </Button>
        </div>
        {conflicts.length > 0 && (
          <p role="alert" className="mb-0 mt-3 text-danger">
            {conflicts.length} key conflict(s): {conflicts.map((c) => `${formatCombo(c.combo)} in ${c.scope}`).join('; ')}
          </p>
        )}
      </div>

      <input className="kt-input mb-4" aria-label="Search shortcuts" placeholder="Search actions" value={q} onChange={(e) => setQ(e.target.value)} />

      {GROUPS.map((g) => {
        const rows = SHORTCUTS.filter((s) => s.group === g && s.scope !== 'dialog' && (!t || s.description.toLowerCase().includes(t) || s.id.includes(t)))
        if (!rows.length) return null
        return (
          <section key={g} className="mb-5">
            <h2 className="mb-1 text-sm font-semibold text-accent-soft">{g}</h2>
            <div className="kt-card divide-y divide-s3">
              {rows.map((s) => {
                const changed = JSON.stringify(map[s.id]) !== JSON.stringify(s.keys)
                const isCap = capturing?.id === s.id
                return (
                  <div key={s.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
                    <div className="min-w-0 flex-1">
                      <div>{s.description}</div>
                      <div className="text-xs text-faint">
                        {s.scope} scope{changed ? ', changed' : ''}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      {isCap ? (
                        <span className="kt-badge info" role="status">
                          Press the new keys, or Esc to cancel
                        </span>
                      ) : (
                        (map[s.id] ?? []).map((k) => <Kbd key={k}>{formatCombo(k)}</Kbd>)
                      )}
                      {!isCap && !(map[s.id] ?? []).length && <span className="text-xs text-faint">unassigned</span>}
                    </div>
                    <Button size="sm" onClick={() => setCapturing({ id: s.id, add: false })} aria-label={`Rebind ${s.description}`}>
                      Rebind
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setCapturing({ id: s.id, add: true })} aria-label={`Add another key for ${s.description}`}>
                      Add key
                    </Button>
                    {changed && (
                      <Button size="sm" variant="ghost" aria-label={`Reset ${s.description}`} onClick={() => resetAction(s.id)}>
                        <RotateCcw size={12} />
                      </Button>
                    )}
                  </div>
                )
              })}
            </div>
          </section>
        )
      })}
      <p className="text-xs text-faint">
        Browser note: Ctrl+W, Ctrl+T, Ctrl+N and Ctrl+R are reserved by browsers and are never used. Ctrl+Shift+Q (quit) and Ctrl+Shift+R (hard reload) may be taken by the browser before this page sees them; remap them here if so.
      </p>
    </div>
  )
}
