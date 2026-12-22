import { useCallback, useEffect, useState } from 'react'
import { Heart, Plus, Search, Trash2 } from 'lucide-react'
import { api } from '../lib/api'
import { serviceLabel } from '../lib/brand'
import { useFetch, useDebounced } from '../lib/hooks'
import type { Language, Page, Project, Voice } from '../lib/types'
import { Button, Empty, Field, Modal, Skeleton, Tabs } from '../components/ui'
import { LIBRARY_LANGS, VoiceRow, langName, usePreviewPlayer } from '../components/VoicePicker'
import CloneWizard from '../components/CloneWizard'
import CastTable from '../components/CastTable'
import { ago, usd } from '../lib/format'
import { confirm, promptText, toast } from '../state/ui'
import { useAuth } from '../state/auth'

type Tab = 'explore' | 'mine' | 'create' | 'cast'

function Explore({ onAdded }: { onAdded: () => void }) {
  const { data: langs } = useFetch<{ items: Language[] }>('/languages')
  const [f, setF] = useState({ q: '', language: 'hi', gender: '', age: '', accent: '', sort: 'usage_character_count_1y' })
  const [sample, setSample] = useState('')
  const [items, setItems] = useState<Voice[] | null>(null)
  const [page, setPage] = useState(0)
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState(false)
  const pv = usePreviewPlayer()
  const search = useCallback(
    async (pg = 0) => {
      setBusy(true)
      try {
        const r = await api.post<{ items: Voice[]; has_more: boolean }>('/voices/explore', { ...f, page: pg, page_size: 50 })
        setItems((old) => {
          const base = pg === 0 ? [] : (old ?? [])
          const seen = new Set(base.map((v) => v.id))
          return [...base, ...r.items.filter((v) => !seen.has(v.id) && (seen.add(v.id), true))]
        })
        setPage(pg)
        setMore(r.has_more)
      } catch {
        /* toast */
      } finally {
        setBusy(false)
      }
    },
    [f],
  )
  // every change of a filter searches again (typing waits a moment)
  const dq = useDebounced(f.q)
  useEffect(() => {
    void search(0)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dq, f.language, f.gender, f.age, f.sort])
  const langCodes = [...new Set([...(langs?.items ?? []).map((l) => l.code), ...LIBRARY_LANGS])]
  const add = async (v: Voice) => {
    const r = await api.post<Voice>(`/voices/${v.id}/add`).catch(() => null)
    if (r) {
      toast.success(`${v.name} added to My voices.`)
      setItems((a) => a?.map((x) => (x.id === v.id ? r : x)) ?? a)
      onAdded()
    }
  }
  return (
    <div>
      <form
        className="kt-card mb-3 grid gap-3 p-3 sm:grid-cols-2 lg:grid-cols-6"
        onSubmit={(e) => {
          e.preventDefault()
          void search(0)
        }}
      >
        <Field label="Search" htmlFor="ex-q">
          <input id="ex-q" className="kt-input" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
        </Field>
        <Field label="Language" htmlFor="ex-l">
          <select id="ex-l" className="kt-select" value={f.language} onChange={(e) => setF({ ...f, language: e.target.value })}>
            <option value="">Any</option>
            {langCodes.map((code) => (
              <option key={code} value={code}>
                {langName(code)}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Gender" htmlFor="ex-g">
          <select id="ex-g" className="kt-select" value={f.gender} onChange={(e) => setF({ ...f, gender: e.target.value })}>
            <option value="">Any</option>
            <option value="female">Female</option>
            <option value="male">Male</option>
            <option value="neutral">Neutral</option>
          </select>
        </Field>
        <Field label="Age" htmlFor="ex-a">
          <select id="ex-a" className="kt-select" value={f.age} onChange={(e) => setF({ ...f, age: e.target.value })}>
            <option value="">Any</option>
            <option value="young">Young</option>
            <option value="middle_aged">Middle aged</option>
            <option value="old">Older</option>
          </select>
        </Field>
        <Field label="Sort" htmlFor="ex-so">
          <select id="ex-so" className="kt-select" value={f.sort} onChange={(e) => setF({ ...f, sort: e.target.value })}>
            <option value="usage_character_count_1y">Most used</option>
            <option value="trending">Trending</option>
            <option value="cloned_by_count">Most added</option>
            <option value="created_date">Newest</option>
          </select>
        </Field>
        <Field label="Accent" htmlFor="ex-ac">
          <input id="ex-ac" className="kt-input" value={f.accent} onChange={(e) => setF({ ...f, accent: e.target.value })} />
        </Field>
        <div className="sm:col-span-2 lg:col-span-4">
          <Field label="Sample text for previews (your own words)" htmlFor="ex-s">
            <input id="ex-s" lang="hi" className="kt-input deva" placeholder="Leave empty for a standard sentence" value={sample} onChange={(e) => setSample(e.target.value)} />
          </Field>
        </div>
        <div className="flex items-end pb-3">
          <Button variant="primary" type="submit" busy={busy}>
            <Search size={14} /> Search
          </Button>
        </div>
      </form>
      {!items && <Skeleton className="h-40" />}
      {items && !items.length && <Empty title="No voices found">Try fewer filters.</Empty>}
      <ul className="kt-card m-0 list-none px-3 p-0">
        {items?.map((v) => (
          <VoiceRow key={v.id} v={v} playing={pv.playing === v.id} loading={pv.loading === v.id} onPlay={() => pv.play(v.id, async () => (await api.post<{ url: string }>(`/voices/${v.id}/preview`, { text: sample, language: f.language || 'hi' })).url)}>
            {v.in_account && v.owner_id ? (
              <span className="kt-badge ok">in My voices</span>
            ) : (
              <Button size="sm" onClick={() => add(v)}>
                <Plus size={13} /> Add to my voices
              </Button>
            )}
          </VoiceRow>
        ))}
        {more && (
          <li className="py-3 text-center">
            <Button size="sm" busy={busy} onClick={() => void search(page + 1)}>
              Show more voices
            </Button>
          </li>
        )}
      </ul>
    </div>
  )
}

function Mine({ reloadKey }: { reloadKey: number }) {
  const { isStaff } = useAuth()
  const [q, setQ] = useState('')
  const dq = useDebounced(q)
  const { data, loading, reload } = useFetch<Page<Voice>>('/voices', { scope: 'mine', q: dq, page_size: 200 })
  const pv = usePreviewPlayer()
  useEffect(() => {
    if (reloadKey) reload()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey])
  const patch = async (v: Voice, b: Partial<Voice>) => {
    if (await api.patch(`/voices/${v.id}`, b).catch(() => null)) reload()
  }
  const del = async (v: Voice) => {
    if (!(await confirm({ title: `Delete "${v.name}"?`, body: v.source === 'clone' ? 'The clone and its stored sample are deleted for good.' : 'It is removed from My voices. It can be added again from Explore.', confirmLabel: 'Delete', danger: true }))) return
    try {
      await api.del(`/voices/${v.id}`, { quiet: true })
      reload()
    } catch (e) {
      if ((e as { code?: string }).code !== 'replacement_required') return toast.error((e as Error).message)
      const others = (data?.items ?? []).filter((x) => x.id !== v.id)
      const name = await promptText({ title: 'This voice is in use', body: `${(e as Error).message} Type the exact name of the replacement: ${others.slice(0, 8).map((o) => o.name).join(', ')}`, confirmLabel: 'Replace and delete', input: { label: 'Replacement voice', required: true } })
      const r = others.find((o) => o.name === name?.trim())
      if (!r) return name ? toast.warn('No voice has that name.') : undefined
      await api.del(`/voices/${v.id}`, { params: { replacement: r.id } }).catch(() => null)
      reload()
    }
  }
  const [detail, setDetail] = useState<Voice | null>(null)
  const clones = data?.items.filter((v) => v.source === 'clone') ?? []
  const lib = data?.items.filter((v) => v.source !== 'clone') ?? []
  const section = (title: string, desc: string, list: Voice[]) => (
    <section className="mb-6" aria-label={title}>
      <h2 className="mb-0 text-base font-semibold">
        {title} <span className="text-sm font-normal text-muted">({list.length})</span>
      </h2>
      <p className="mb-2 mt-0 text-sm text-muted">{desc}</p>
      {!list.length ? (
        <p className="text-faint">None yet.</p>
      ) : (
        <ul className="kt-card m-0 list-none p-0 px-3">
          {list.map((v) => (
            <VoiceRow key={v.id} v={v} playing={pv.playing === v.id} loading={pv.loading === v.id} onPlay={() => pv.play(v.id, async () => (await api.post<{ url: string }>(`/voices/${v.id}/preview`, { language: v.languages?.[0] ?? 'hi' })).url)}>
              <Button size="sm" variant="ghost" icon aria-label={v.favourite ? `Unfavourite ${v.name}` : `Favourite ${v.name}`} aria-pressed={v.favourite} onClick={() => patch(v, { favourite: !v.favourite })}>
                <Heart size={14} fill={v.favourite ? 'currentColor' : 'none'} />
              </Button>
              <Button size="sm" onClick={() => setDetail(v)}>
                Details
              </Button>
              {isStaff && (
                <Button size="sm" variant="ghost" icon aria-label={`Delete ${v.name}`} onClick={() => del(v)}>
                  <Trash2 size={14} />
                </Button>
              )}
            </VoiceRow>
          ))}
        </ul>
      )}
    </section>
  )
  return (
    <div>
      <input className="kt-input mb-3 sm:max-w-sm" aria-label="Search my voices" placeholder="Search my voices" value={q} onChange={(e) => setQ(e.target.value)} />
      {loading && !data && <Skeleton className="h-40" />}
      {data && (
        <>
          {section('Voices we created (clones)', 'Cloned from a real person with consent. Only coordinators can create or delete them.', clones)}
          {section('Library voices', 'Added from the Dubbing Studio voice library.', lib)}
        </>
      )}
      {detail && <VoiceDetail v={detail} canEdit={isStaff || true} onClose={() => setDetail(null)} onSave={async (b) => (await patch(detail, b), setDetail(null))} onVariant={async () => {
        const r = await api.post(`/voices/${detail.id}/variant`).catch(() => null)
        if (r) {
          toast.success('Variant created.')
          reload()
          setDetail(null)
        }
      }} isStaff={isStaff} />}
    </div>
  )
}

function VoiceDetail({ v, onClose, onSave, onVariant, isStaff }: { v: Voice; canEdit: boolean; isStaff: boolean; onClose: () => void; onSave: (b: Partial<Voice>) => void; onVariant: () => void }) {
  const [name, setName] = useState(v.name)
  const [notes, setNotes] = useState(v.notes)
  const [tags, setTags] = useState(v.tags.join(', '))
  return (
    <Modal
      title={v.name}
      onClose={onClose}
      footer={
        <>
          {isStaff && <Button onClick={onVariant}>Create a variant</Button>}
          <Button variant="primary" onClick={() => onSave({ name, notes, tags: tags.split(',').map((t) => t.trim()).filter(Boolean) })}>
            Save
          </Button>
        </>
      }
    >
      <Field label="Name" htmlFor="vd-n">
        <input id="vd-n" className="kt-input" value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label="Notes" htmlFor="vd-no">
        <textarea id="vd-no" className="kt-textarea" value={notes} onChange={(e) => setNotes(e.target.value)} />
      </Field>
      <Field label="Tags (comma separated)" htmlFor="vd-t">
        <input id="vd-t" className="kt-input" value={tags} onChange={(e) => setTags(e.target.value)} />
      </Field>
      <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">Provider</dt>
        <dd className="m-0">{serviceLabel(v.provider)}</dd>
        <dt className="text-muted">Languages</dt>
        <dd className="m-0">{v.languages.join(', ') || 'any'}</dd>
        <dt className="text-muted">Source</dt>
        <dd className="m-0">{v.source === 'clone' ? 'Created by us (clone)' : 'Provider library'}</dd>
        <dt className="text-muted">Consent</dt>
        <dd className="m-0">{v.source === 'clone' ? (v.consent ? 'On file' : 'Missing') : 'Not needed'}</dd>
        <dt className="text-muted">Created</dt>
        <dd className="m-0">{ago(v.created_at)}</dd>
        <dt className="text-muted">Last used</dt>
        <dd className="m-0">{v.last_used ? ago(v.last_used) : 'never'}</dd>
        <dt className="text-muted">Projects using it</dt>
        <dd className="m-0">{v.projects_using}</dd>
        <dt className="text-muted">Estimated spend</dt>
        <dd className="m-0">{usd(v.spend_usd)}</dd>
        {v.project_id && (
          <>
            <dt className="text-muted">Project of origin</dt>
            <dd className="m-0 mono text-xs">{v.project_id}</dd>
          </>
        )}
      </dl>
    </Modal>
  )
}

function Cast() {
  const { data } = useFetch<Page<Project>>('/projects', { page_size: 100 })
  const [pid, setPid] = useState('')
  return (
    <div>
      <Field label="Project" htmlFor="cast-p">
        <select id="cast-p" className="kt-select sm:max-w-sm" value={pid} onChange={(e) => setPid(e.target.value)}>
          <option value="">Choose a project</option>
          {data?.items.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </Field>
      {pid ? <CastTable projectId={pid} /> : <Empty title="Pick a project">See which voice each speaker uses, swap it, and preview it on their own line.</Empty>}
    </div>
  )
}

export default function Voices() {
  const { isStaff } = useAuth()
  const [tab, setTab] = useState<Tab>('explore')
  const [wizard, setWizard] = useState(false)
  const [bump, setBump] = useState(0)
  return (
    <div className="mx-auto max-w-5xl p-4 sm:p-6">
      <h1 className="mt-0 font-display text-2xl font-semibold">Voices</h1>
      <Tabs<Tab>
        label="Voices sections"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: 'explore', label: 'Explore' },
          { id: 'mine', label: 'My voices' },
          { id: 'create', label: 'Create a voice' },
          { id: 'cast', label: 'Project cast' },
        ]}
      />
      <div className="pt-4">
        {tab === 'explore' && <Explore onAdded={() => setBump((b) => b + 1)} />}
        {tab === 'mine' && <Mine reloadKey={bump} />}
        {tab === 'cast' && <Cast />}
        {tab === 'create' && (
          <div className="kt-card p-5">
            <h2 className="mt-0 text-base font-semibold">Clone a voice</h2>
            <p className="text-muted">Make a new voice from an uploaded sample or a recording. Consent from the speaker is required before anything is created. You can also clone a speaker's voice from their best lines inside a project (Speakers tab in the studio).</p>
            {isStaff ? <Button variant="primary" onClick={() => setWizard(true)}>Start the wizard</Button> : <p className="text-warn">Only coordinators and admins can create voices.</p>}
          </div>
        )}
      </div>
      {wizard && <CloneWizard target={{ kind: 'upload', language: 'hi' }} onClose={() => setWizard(false)} onDone={() => (setBump((b) => b + 1), setTab('mine'))} />}
    </div>
  )
}
