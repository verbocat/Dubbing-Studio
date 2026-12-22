import { useState } from 'react'
import { ArrowLeft, CheckCheck, ChevronDown, Cloud, CloudOff, Download, Keyboard, Loader2, Redo2, Send, Undo2, WifiOff } from 'lucide-react'
import { api } from '../lib/api'
import { useSel } from '../lib/store'
import { Button, Field, MODE_LABEL, Modal, StateBadge } from '../components/ui'
import { ThemeToggle } from '../components/Shell'
import { bytes } from '../lib/format'
import { confirm, toast } from '../state/ui'
import { useAuth } from '../state/auth'
import { runAction } from '../keyboard/dispatcher'
import { useAiOnly, useMyVoices } from './bits'
import { LibraryVoiceButton } from './libraryVoice'
import { useStudio } from './store'
import { BatchActing, BatchTweaks } from './tweaks'

function SaveStatus() {
  const ctl = useStudio()
  const { status, pending } = useSel(ctl.store, (s) => s.save)
  const jobs = useSel(ctl.store, (s) => s.jobsRunning)
  // name the work that is really running: a tweak only rebuilds the mix, it does not make new voice
  const work = useSel(ctl.store, (s) =>
    s.segments.some((x) => x.activity === 'translating') ? 'Translating'
      : s.segments.some((x) => x.activity === 'voicing') ? 'Generating voice'
        : s.jobStep === 'qc_export' || s.jobStep === 'download' ? 'Updating export files'
          : 'Updating mix')
  const map = {
    idle: { icon: <Cloud size={14} />, text: 'Autosave on', tone: 'text-muted' },
    saving: { icon: <Loader2 size={14} className="animate-spin" />, text: `Saving${pending > 1 ? ` ${pending} edits` : ''}`, tone: 'text-muted' },
    saved: { icon: <Cloud size={14} />, text: 'All changes saved', tone: 'text-success' },
    offline: { icon: <WifiOff size={14} />, text: `Offline: ${pending} edit${pending === 1 ? '' : 's'} kept on this device`, tone: 'text-warn' },
    error: { icon: <CloudOff size={14} />, text: 'Needs your attention', tone: 'text-danger' },
  }[status]
  return (
    <span className="flex items-center gap-3 text-xs" role="status" aria-live="polite">
      <span className={`flex items-center gap-1 ${map.tone}`}>
        {map.icon} {map.text}
      </span>
      {jobs > 0 && (
        <span className="flex items-center gap-1 text-accent-soft">
          <Loader2 size={12} className="animate-spin" /> {work}
        </span>
      )}
    </span>
  )
}

function BatchDialog({ onClose }: { onClose: () => void }) {
  const ctl = useStudio()
  const speakers = useSel(ctl.store, (s) => s.speakers)
  const voices = useMyVoices()
  const aiOnly = useAiOnly()
  const [sp, setSp] = useState(speakers[0]?.id ?? '')
  const [voice, setVoice] = useState('')
  const [picked, setPicked] = useState<{ id: string; name: string } | null>(null)
  const stale = useSel(ctl.store, (s) => s.segments.filter((x) => x.audio_stale && x.translation.trim()).length)
  const done = (msg: string) => (toast.success(msg), ctl.refreshSegments())
  return (
    <Modal title="Batch actions" onClose={onClose} width={520}>
      <section className="mb-4">
        <h3 className="m-0 mb-1 text-sm">Regenerate all stale audio</h3>
        <p className="m-0 mb-2 text-muted">{stale} lines have audio that is out of date. This uses the voice service and may cost money.</p>
        <Button
          variant="primary"
          disabled={!stale}
          onClick={async () => {
            if (!(await confirm({ title: `Regenerate ${stale} lines?`, confirmLabel: 'Regenerate' }))) return
            const n = await ctl.regenerateStale()
            if (n !== null) {
              done(`Generating ${n} lines.`)
              onClose()
            }
          }}
        >
          Regenerate {stale} lines
        </Button>
      </section>
      <hr className="border-s4" />
      <Field label="Speaker" htmlFor="b-sp">
        <select id="b-sp" className="kt-select" value={sp} onChange={(e) => setSp(e.target.value)}>
          {speakers.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
      </Field>
      {!aiOnly && (
        <div className="mb-4">
          <Button
            onClick={async () => {
              const r = await ctl.post<{ count: number }>('/segments/bulk', { speaker_id: sp, action: 'approve' })
              if (r) done(`Approved ${r.count} lines.`)
            }}
          >
            <CheckCheck size={14} /> Approve all of this speaker
          </Button>
        </div>
      )}
      <BatchTweaks speakerId={sp} />
      <BatchActing speakerId={sp} />
      <Field label="Apply a voice to all lines of this speaker" htmlFor="b-vo">
        <select id="b-vo" className="kt-select" value={voice} onChange={(e) => setVoice(e.target.value)}>
          <option value="">Choose a voice</option>
          <option value="__own__">Speaker's own voice (remove line voices)</option>
          {picked && !voices.some((x) => x.id === picked.id) && <option value={picked.id}>{picked.name} (library)</option>}
          {voices.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name}
            </option>
          ))}
        </select>
        <LibraryVoiceButton
          onPick={(v) => {
            setPicked({ id: v.id, name: v.name })
            setVoice(v.id)
          }}
        />
      </Field>
      <Button
        disabled={!voice}
        onClick={async () => {
          const r = await ctl.bulk({ speaker_id: sp }, 'voice', { value: voice === '__own__' ? null : voice })
          if (r) done(`Voice applied to ${r.count} lines. Regenerate them to hear it.`)
        }}
      >
        Apply voice to all lines
      </Button>
    </Modal>
  )
}

type ExportFile = { name: string; size: number; url: string }
/* The File System Access API (Chrome and Edge) lets the user pick a folder; other browsers download into Downloads. */
type DirHandle = { name: string; getDirectoryHandle: (n: string, o?: { create?: boolean }) => Promise<DirHandle>; getFileHandle: (n: string, o?: { create?: boolean }) => Promise<{ createWritable: () => Promise<WritableStream> }> }
const canPickDir = typeof window !== 'undefined' && 'showDirectoryPicker' in window
// called on window itself: a detached reference throws "Illegal invocation" in Chrome
const pickDir = (o: { id?: string; mode?: string }) => (window as unknown as { showDirectoryPicker: (o: { id?: string; mode?: string }) => Promise<DirHandle> }).showDirectoryPicker(o)
const safeName = (s: string) =>
  Array.from(s, (c) => (c.charCodeAt(0) < 32 || '<>:"/\\|?*'.includes(c) ? '_' : c))
    .join('')
    .replace(/[. ]+$/, '')
    .trim()
    .slice(0, 80) || 'export'

/** Copy the exported files into a folder the user chose. Each file is streamed, so large videos are fine. */
async function saveToFolder(dir: DirHandle, files: ExportFile[], onFile: (i: number) => void): Promise<number> {
  let n = 0
  for (const [i, f] of files.entries()) {
    onFile(i)
    const res = await fetch(f.url, { credentials: 'same-origin' })
    if (!res.ok || !res.body) throw new Error(`Could not read ${f.name} (${res.status}).`)
    const fh = await dir.getFileHandle(safeName(f.name.split('/').pop() || f.name), { create: true })
    await res.body.pipeTo(await fh.createWritable())
    n++
  }
  return n
}

function ExportDialog({ onClose }: { onClose: () => void }) {
  const ctl = useStudio()
  const project = useSel(ctl.store, (s) => s.project)
  const [files, setFiles] = useState<ExportFile[] | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  const sub = `${safeName(project?.name ?? 'Project')} - dub export`
  const exportOnServer = async (): Promise<ExportFile[] | null> => {
    await ctl.flushNow()
    try {
      await api.post(`/projects/${ctl.pid}/export`)
      const r = await api.get<{ items: ExportFile[] }>(`/projects/${ctl.pid}/exports`)
      setFiles(r.items)
      await ctl.reloadProject()
      return r.items
    } catch {
      return null /* toast shows the reason, such as open QC blockers */
    }
  }
  const run = async () => {
    setSaved(null)
    let dir: DirHandle | null = null
    if (canPickDir) {
      // ask for the folder first: the browser only opens the picker straight after a click
      try {
        dir = await pickDir({ id: 'noun-dub-export', mode: 'readwrite' })
      } catch {
        return // the user closed the folder picker: nothing is exported
      }
    }
    setBusy('Exporting')
    try {
      const out = await exportOnServer()
      if (!out) return
      if (!out.length) return void toast.error('The export made no files.')
      if (dir) {
        const target = await dir.getDirectoryHandle(sub, { create: true })
        const n = await saveToFolder(target, out, (i) => setBusy(`Saving ${i + 1} of ${out.length}`))
        const where = `${dir.name}\\${sub}`
        setSaved(where)
        toast.success(`Saved ${n} files to ${where}.`)
      } else {
        for (const f of out) {
          const a = document.createElement('a')
          a.href = f.url
          a.download = f.name
          a.click()
          await new Promise((r) => setTimeout(r, 400))
        }
        toast.info('Your browser cannot choose a folder, so the files went to your Downloads folder.')
      }
    } catch (e) {
      toast.error(`The files were exported but could not be saved to that folder: ${(e as Error).message}`)
    } finally {
      setBusy(null)
    }
  }
  const list = async () => {
    const r = await api.get<{ items: ExportFile[] }>(`/projects/${ctl.pid}/exports`).catch(() => null)
    if (r) setFiles(r.items)
  }
  return (
    <Modal title="Export" onClose={onClose} width={560}>
      <p className="mt-0 text-muted">Exports the dubbed audio, stems, subtitles and reports. It needs the final mix and no open QC blockers.</p>
      <p className="mt-0 text-xs text-faint">
        {canPickDir
          ? `Export now asks where to save. The files go into a new folder named "${sub}" inside the folder you pick. The picker opens in the folder you used last time.`
          : 'This browser cannot choose a folder (use Chrome or Edge for that). The files will go to your Downloads folder.'}
      </p>
      <div className="mb-3 flex items-center gap-2">
        <Button variant="primary" busy={!!busy} onClick={run}>
          {canPickDir ? 'Export now and choose folder' : 'Export now'}
        </Button>
        <Button onClick={list}>Show earlier exports</Button>
        {busy && <span className="text-xs text-muted">{busy}...</span>}
      </div>
      {saved && (
        <p className="mt-0 text-xs text-success" role="status">
          Saved to {saved}
        </p>
      )}
      {files && (
        <ul className="m-0 max-h-72 list-none overflow-auto p-0" aria-label="Exported files">
          {files.map((f) => (
            <li key={f.name} className="flex items-center justify-between border-b border-s3 py-1.5">
              <a href={f.url} download={f.name}>
                {f.name}
              </a>
              <span className="mono text-xs text-muted">{bytes(f.size)}</span>
            </li>
          ))}
          {!files.length && <li className="text-muted">Nothing exported yet.</li>}
        </ul>
      )}
    </Modal>
  )
}

export default function Topbar({ onBack }: { onBack: () => void }) {
  const ctl = useStudio()
  const { isStaff, user } = useAuth()
  const project = useSel(ctl.store, (s) => s.project)
  const aiOnly = useAiOnly()
  const canUndo = useSel(ctl.store, (s) => s.canUndo)
  const canRedo = useSel(ctl.store, (s) => s.canRedo)
  const [batch, setBatch] = useState(false)
  const [exp, setExp] = useState(false)
  if (!project) return null

  const submit = async () => {
    await ctl.flushNow()
    const r = await ctl.post<{ submitted: number; still_open: number }>('/submit')
    if (r) toast.success(`Submitted ${r.submitted} lines for review.${r.still_open ? ` ${r.still_open} still need work.` : ''}`)
    ctl.refreshSegments()
  }
  const signoff = async () => {
    await ctl.flushNow()
    if (!(await confirm({ title: 'Sign off this project?', body: 'Every reviewed line becomes approved and the voice and final mix are generated. This can use paid services.', confirmLabel: 'Sign off' }))) return
    try {
      await api.post(`/projects/${ctl.pid}/signoff`, {}, { quiet: true })
    } catch (e) {
      const err = e as { code?: string; detail?: string }
      if (err.code === 'unresolved_lines') {
        if (!(await confirm({ title: 'Some lines still need work', body: `${err.detail} Sign off anyway and leave them out?`, confirmLabel: 'Sign off anyway', danger: true }))) return
        await api.post(`/projects/${ctl.pid}/signoff`, { force: true }).catch(() => null)
      } else {
        toast.error(err.detail ?? 'Sign-off failed.')
        return
      }
    }
    toast.success('Signed off. Generating voice and mix.')
    ctl.set((s) => ({ jobsRunning: s.jobsRunning + 1 }))
    await ctl.reloadProject()
  }

  return (
    <header className="flex flex-wrap items-center gap-2 border-b border-s4 bg-s1 px-3 py-1.5">
      <Button variant="ghost" icon aria-label="Back to projects" onClick={onBack}>
        <ArrowLeft size={16} />
      </Button>
      <div className="min-w-0">
        <h1 className="m-0 max-w-[28ch] truncate font-display text-[15px] font-semibold" title={project.name}>
          {project.name}
        </h1>
      </div>
      <StateBadge state={project.state} />
      <span className="kt-badge hidden sm:inline-flex">{MODE_LABEL[project.mode]}</span>
      <span className="mx-1 hidden h-5 w-px bg-s5 sm:block" />
      <Button icon size="sm" aria-label="Undo" action="edit.undo" disabled={!canUndo} onClick={() => ctl.undo()}>
        <Undo2 size={14} />
      </Button>
      <Button icon size="sm" aria-label="Redo" action="edit.redo" disabled={!canRedo} onClick={() => ctl.redo()}>
        <Redo2 size={14} />
      </Button>
      <SaveStatus />
      <span className="flex-1" />
      <Button size="sm" onClick={() => setBatch(true)}>
        Batch <ChevronDown size={12} />
      </Button>
      {user?.role === 'linguist' || project.mode !== 'ai_only' ? (
        <Button size="sm" onClick={submit}>
          <Send size={13} /> Submit for review
        </Button>
      ) : null}
      {isStaff && (
        <>
          {!aiOnly && (
            <Button size="sm" variant="primary" onClick={signoff}>
              <CheckCheck size={13} /> Sign off
            </Button>
          )}
          <Button size="sm" onClick={() => setExp(true)}>
            <Download size={13} /> Export
          </Button>
        </>
      )}
      <Button size="sm" icon variant="ghost" aria-label="Keyboard shortcuts" action="app.cheatsheet" onClick={() => runAction('app.cheatsheet')}>
        <Keyboard size={15} />
      </Button>
      <ThemeToggle />
      {batch && <BatchDialog onClose={() => setBatch(false)} />}
      {exp && <ExportDialog onClose={() => setExp(false)} />}
    </header>
  )
}
