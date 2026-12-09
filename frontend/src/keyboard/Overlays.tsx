import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { Search } from 'lucide-react'
import { Modal } from '../components/ui'
import { GROUPS, SHORTCUTS, formatKeys } from './shortcuts'
import { useKeymap, effectiveKeymap } from './keymap'
import { hasHandler, runAction, useShortcutHandlers } from './dispatcher'

function Keys({ id }: { id: string }) {
  useKeymap()
  const keys = effectiveKeymap()[id] ?? []
  if (!keys.length) return <span className="text-faint">unassigned</span>
  return (
    <span className="flex flex-wrap justify-end gap-1">
      {keys.map((k) => (
        <kbd key={k} className="kt-kbd">
          {formatKeys([k])}
        </kbd>
      ))}
    </span>
  )
}

export function CheatSheet({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" onClose={onClose} width={920}>
      <p className="mt-0 text-muted">
        Press <kbd className="kt-kbd">Esc</kbd> to close. Change any key in Settings, Keyboard. Shift+Click and Ctrl+Click select a range or several segments.
      </p>
      <div className="columns-1 gap-6 md:columns-2">
        {GROUPS.map((g) => (
          <section key={g} className="mb-4 break-inside-avoid">
            <h3 className="m-0 mb-1 text-sm font-semibold text-accent-soft">{g}</h3>
            <dl className="m-0">
              {SHORTCUTS.filter((s) => s.group === g && s.scope !== 'dialog').map((s) => (
                <div key={s.id} className="flex items-center justify-between gap-3 border-b border-s3 py-1">
                  <dt className="text-sm">{s.description}</dt>
                  <dd className="m-0">
                    <Keys id={s.id} />
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
    </Modal>
  )
}

interface Cmd {
  id: string
  label: string
  group: string
  run: () => void
  enabled: boolean
  keys?: string
}

export function CommandPalette({ onClose }: { onClose: () => void }) {
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const nav = useNavigate()
  const listRef = useRef<HTMLUListElement>(null)
  useKeymap()
  const nav_cmds: Cmd[] = [
    { id: 'nav.projects', label: 'Go to Projects', group: 'Navigate', run: () => nav('/'), enabled: true },
    { id: 'nav.new', label: 'New project', group: 'Navigate', run: () => nav('/projects/new'), enabled: true },
    { id: 'nav.voices', label: 'Go to Voices', group: 'Navigate', run: () => nav('/voices'), enabled: true },
    { id: 'nav.labs', label: 'Go to TTS and Separation labs', group: 'Navigate', run: () => nav('/labs'), enabled: true },
    { id: 'nav.keys', label: 'Keyboard settings', group: 'Navigate', run: () => nav('/settings/keyboard'), enabled: true },
    { id: 'nav.admin', label: 'Admin', group: 'Navigate', run: () => nav('/admin'), enabled: true },
  ]
  const cmds = useMemo<Cmd[]>(
    () => [
      ...nav_cmds,
      ...SHORTCUTS.filter((s) => s.scope !== 'dialog' && s.id !== 'app.palette').map((s) => ({
        id: s.id,
        label: s.description,
        group: s.group,
        enabled: hasHandler(s.id),
        keys: formatKeys((effectiveKeymap()[s.id] ?? []).slice(0, 2)),
        run: () => runAction(s.id),
      })),
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase()
    const m = t ? cmds.filter((c) => (c.label + ' ' + c.group).toLowerCase().includes(t)) : cmds
    return [...m].sort((a, b) => Number(b.enabled) - Number(a.enabled)).slice(0, 60)
  }, [q, cmds])
  useEffect(() => setSel(0), [q])
  useEffect(() => {
    listRef.current?.children[sel]?.scrollIntoView({ block: 'nearest' })
  }, [sel])
  const go = (c?: Cmd) => {
    if (!c || !c.enabled) return
    onClose()
    setTimeout(c.run, 30)
  }
  return (
    <Modal title="Command palette" onClose={onClose} width={560}>
      <div className="relative mb-3">
        <Search size={16} className="absolute left-3 top-2.5 text-faint" aria-hidden />
        <input
          autoFocus
          className="kt-input pl-9"
          role="combobox"
          aria-expanded
          aria-controls="palette-list"
          aria-label="Search actions"
          placeholder="Search every action"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              setSel((s) => Math.min(shown.length - 1, s + 1))
              e.preventDefault()
            }
            if (e.key === 'ArrowUp') {
              setSel((s) => Math.max(0, s - 1))
              e.preventDefault()
            }
            if (e.key === 'Enter') go(shown[sel])
          }}
        />
      </div>
      <ul id="palette-list" ref={listRef} role="listbox" className="m-0 max-h-80 list-none overflow-auto p-0">
        {shown.map((c, i) => (
          <li
            key={c.id}
            role="option"
            aria-selected={i === sel}
            aria-disabled={!c.enabled}
            className={`flex cursor-pointer items-center justify-between gap-3 rounded-r2 px-3 py-1.5 ${i === sel ? 'bg-s4' : ''} ${c.enabled ? '' : 'opacity-50'}`}
            onMouseEnter={() => setSel(i)}
            onClick={() => go(c)}
          >
            <span>
              {c.label} <span className="text-xs text-faint">{c.group}</span>
            </span>
            {c.keys && <span className="mono text-xs text-muted">{c.keys}</span>}
          </li>
        ))}
        {!shown.length && <li className="p-3 text-muted">Nothing matches.</li>}
      </ul>
    </Modal>
  )
}

/** Global overlays: Ctrl+K palette and ? cheat sheet. */
export function GlobalOverlays() {
  const [open, setOpen] = useState<'palette' | 'cheat' | null>(null)
  useShortcutHandlers({
    'app.palette': () => setOpen((o) => (o === 'palette' ? null : 'palette')),
    'app.cheatsheet': () => setOpen((o) => (o === 'cheat' ? null : 'cheat')),
  })
  if (open === 'cheat') return <CheatSheet onClose={() => setOpen(null)} />
  if (open === 'palette') return <CommandPalette onClose={() => setOpen(null)} />
  return null
}
