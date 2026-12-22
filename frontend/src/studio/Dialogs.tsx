import { useEffect, useState } from 'react'
import { useSel } from '../lib/store'
import { Button, Field, Modal } from '../components/ui'
import { confirm, toast } from '../state/ui'
import { useStudio } from './store'
import { useDubLang } from './bits'

export function ConflictDialog() {
  const ctl = useStudio()
  const dubLang = useDubLang()
  const c = useSel(ctl.store, (s) => s.conflict)
  const [merged, setMerged] = useState('')
  useEffect(() => {
    if (c) setMerged(String(c.mine.translation ?? c.theirs.translation))
  }, [c])
  if (!c) return null
  const mine = c.mine.translation as string | undefined
  return (
    <Modal
      title="Someone else changed this line"
      onClose={() => void ctl.resolveConflict('theirs')}
      width={720}
      footer={
        <>
          <Button onClick={() => void ctl.resolveConflict('theirs')}>Use their version</Button>
          <Button onClick={() => void ctl.resolveConflict({ text: merged })}>Save merged text</Button>
          <Button variant="primary" onClick={() => void ctl.resolveConflict('mine')}>
            Keep mine (overwrite)
          </Button>
        </>
      }
    >
      <p className="mt-0 text-muted">The line was edited by another person after you opened it. Pick which version to keep, or combine them.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <div className="kt-label">Their version (revision {c.theirs.revision})</div>
          <div lang={dubLang} dir="auto" className="deva kt-card min-h-16 whitespace-pre-wrap p-2">
            {c.theirs.translation || <span className="text-faint">empty</span>}
          </div>
        </div>
        <div>
          <div className="kt-label">Your version</div>
          <div lang={dubLang} dir="auto" className="deva kt-card min-h-16 whitespace-pre-wrap p-2">
            {mine ?? <span className="text-faint">You changed timing or settings, not the text.</span>}
          </div>
        </div>
      </div>
      <Field label="Merged text (used by Save merged text)" htmlFor="merge-text">
        <textarea id="merge-text" lang={dubLang} dir="auto" className="kt-textarea deva" value={merged} onChange={(e) => setMerged(e.target.value)} />
      </Field>
    </Modal>
  )
}

export function FindReplace() {
  const ctl = useStudio()
  const dubLang = useDubLang()
  const open = useSel(ctl.store, (s) => s.findOpen)
  const q = useSel(ctl.store, (s) => s.filters.q)
  const [rep, setRep] = useState('')
  const [cs, setCs] = useState(false)
  if (!open) return null
  const close = () => ctl.set({ findOpen: null })
  const matches = q ? ctl.s.segments.filter((s) => (cs ? s.translation.includes(q) : s.translation.toLowerCase().includes(q.toLowerCase()))) : []
  const doReplace = async () => {
    if (!q || !matches.length) return
    if (!(await confirm({ title: `Replace in ${matches.length} line${matches.length > 1 ? 's' : ''}?`, body: `"${q}" becomes "${rep}" in the target text. Voice for these lines will need regenerating. One Undo puts all of them back.`, confirmLabel: 'Replace all' }))) return
    const esc = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const re = new RegExp(esc, cs ? 'g' : 'gi')
    ctl.patchMany(matches.map((s) => ({ id: s.id, fields: { translation: s.translation.replace(re, () => rep) } })), 'Replace all')
    toast.success(`Replaced in ${matches.length} line${matches.length > 1 ? 's' : ''}.`)
    close()
  }
  return (
    <Modal
      title={open === 'replace' ? 'Find and replace' : 'Find'}
      onClose={close}
      width={460}
      footer={
        <>
          <Button
            onClick={() => {
              ctl.set({ filters: { ...ctl.s.filters, q: '' } })
              close()
            }}
          >
            Clear
          </Button>
          {open === 'replace' && (
            <Button variant="primary" disabled={!matches.length} onClick={doReplace}>
              Replace all ({matches.length})
            </Button>
          )}
          {open === 'find' && (
            <Button variant="primary" onClick={close}>
              Done
            </Button>
          )}
        </>
      }
    >
      <Field label="Find in source and target text" htmlFor="find-q">
        <input id="find-q" autoFocus lang={dubLang} dir="auto" className="kt-input deva" value={q} onChange={(e) => ctl.set({ filters: { ...ctl.s.filters, q: e.target.value } })} />
      </Field>
      {open === 'replace' && (
        <Field label="Replace with (target text only)" htmlFor="find-r">
          <input id="find-r" lang={dubLang} dir="auto" className="kt-input deva" value={rep} onChange={(e) => setRep(e.target.value)} />
        </Field>
      )}
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={cs} onChange={(e) => setCs(e.target.checked)} /> Match case
      </label>
      <p className="mb-0 text-muted">{q ? `${ctl.visible().length} lines match. The list is filtered while this is set.` : 'Type to filter the list.'}</p>
    </Modal>
  )
}

export function OverlapDialog({ onClose }: { onClose: () => void }) {
  const ctl = useStudio()
  const speakers = useSel(ctl.store, (s) => s.speakers)
  const seg = ctl.primarySeg
  const others = speakers.filter((s) => s.id !== seg?.speaker_id)
  const [sp, setSp] = useState(others[0]?.id ?? '')
  const [busy, setBusy] = useState(false)
  if (!seg) {
    return (
      <Modal title="Add an overlapping line" onClose={onClose}>
        Select a line first. The new line starts and ends at the same time as the selected one.
      </Modal>
    )
  }
  const go = async () => {
    setBusy(true)
    const r = await ctl.post<import('../lib/types').Segment>('/segments', { speaker_id: sp, start: seg.start, end: seg.end, text: '', translation: '' })
    setBusy(false)
    if (r) {
      ctl.replaceSegment(r)
      ctl.selectOnly(r.id)
      ctl.set({ tab: 'script', focusReq: { what: 'text', n: Date.now() } })
      onClose()
    }
  }
  return (
    <Modal
      title="Add an overlapping line"
      onClose={onClose}
      width={420}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={busy} disabled={!sp} onClick={go}>
            Add line
          </Button>
        </>
      }
    >
      <p className="mt-0 text-muted">Adds an empty line for another speaker over the selected line, in its own sub-lane. Write the translation next.</p>
      <Field label="Speaker" htmlFor="ov-sp">
        <select id="ov-sp" className="kt-select" value={sp} onChange={(e) => setSp(e.target.value)}>
          {others.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
      </Field>
      {!others.length && <p className="text-danger">This project has only one speaker. Split a speaker in the Speakers tab first.</p>}
    </Modal>
  )
}
