import { useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { FilePlus2, LayoutGrid, List, Search, Trash2 } from 'lucide-react'
import { useFetch, useDebounced } from '../lib/hooks'
import { api } from '../lib/api'
import type { Page, Project } from '../lib/types'
import { Button, Empty, ErrorNote, MODE_LABEL, ProgressBar, Skeleton, StateBadge } from '../components/ui'
import { useAuth } from '../state/auth'
import { ago } from '../lib/format'
import { confirm, toast } from '../state/ui'

const STATES = ['created', 'processing', 'in_review', 'qc_blocked', 'exported', 'failed']

export function projectLink(p: Project, role?: string) {
  if (role === 'linguist') return `/work/${p.id}`
  if (p.state === 'created' || p.state === 'processing' || p.state === 'failed') return `/projects/${p.id}`
  return `/projects/${p.id}/studio`
}

export default function Dashboard() {
  const { isStaff, user } = useAuth()
  const nav = useNavigate()
  const [view, setView] = useState<'cards' | 'list'>(() => (localStorage.getItem('noun.view') as 'cards' | 'list') || 'cards')
  const [q, setQ] = useState('')
  const [state, setState] = useState('')
  const [mode, setMode] = useState('')
  const [page, setPage] = useState(1)
  const dq = useDebounced(q)
  const { data, loading, error, reload } = useFetch<Page<Project>>('/projects', { q: dq, state, mode, page, page_size: 12 })
  const setV = (v: 'cards' | 'list') => {
    setView(v)
    localStorage.setItem('noun.view', v)
  }
  const del = async (p: Project) => {
    if (!(await confirm({ title: `Delete "${p.name}"?`, body: 'The video, all lines, audio and any voice clones made for this project will be removed. This cannot be undone.', confirmLabel: 'Delete project', danger: true }))) return
    try {
      await api.del(`/projects/${p.id}`)
      toast.success('Project deleted.')
      reload()
    } catch {
      /* toast shown by the client */
    }
  }
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1
  return (
    <div className="mx-auto max-w-7xl p-4 sm:p-6">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="m-0 mr-auto font-display text-2xl font-semibold">Projects</h1>
        <div className="relative w-full sm:w-64">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint" aria-hidden />
          <input className="kt-input pl-9" placeholder="Search projects" aria-label="Search projects" value={q} onChange={(e) => (setQ(e.target.value), setPage(1))} />
        </div>
        <select className="kt-select !w-auto" aria-label="Filter by state" value={state} onChange={(e) => (setState(e.target.value), setPage(1))}>
          <option value="">All states</option>
          {STATES.map((s) => (
            <option key={s} value={s}>
              {s.replace('_', ' ')}
            </option>
          ))}
        </select>
        <select className="kt-select !w-auto" aria-label="Filter by mode" value={mode} onChange={(e) => (setMode(e.target.value), setPage(1))}>
          <option value="">All modes</option>
          {Object.entries(MODE_LABEL).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
        <div className="flex gap-1" role="group" aria-label="View">
          <Button icon aria-label="Card view" aria-pressed={view === 'cards'} onClick={() => setV('cards')}>
            <LayoutGrid size={15} />
          </Button>
          <Button icon aria-label="List view" aria-pressed={view === 'list'} onClick={() => setV('list')}>
            <List size={15} />
          </Button>
        </div>
        {isStaff && (
          <Button variant="primary" onClick={() => nav('/projects/new')}>
            <FilePlus2 size={15} /> New project
          </Button>
        )}
      </div>

      {error && <ErrorNote error={error} retry={reload} />}
      {loading && !data && (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-36" />
          ))}
        </div>
      )}
      {data && data.items.length === 0 && (
        <Empty title={q || state || mode ? 'No projects match' : 'No projects yet'} action={isStaff && !q ? <Button variant="primary" onClick={() => nav('/projects/new')}>Create your first project</Button> : undefined}>
          {q || state || mode ? 'Try clearing the filters.' : isStaff ? 'Upload a video to start dubbing it.' : 'You will see projects here once a coordinator assigns you.'}
        </Empty>
      )}

      {data && data.items.length > 0 && view === 'cards' && (
        <ul className="m-0 grid list-none gap-3 p-0 sm:grid-cols-2 lg:grid-cols-3">
          {data.items.map((p) => (
            <li key={p.id} className="kt-card flex flex-col gap-2 p-4">
              <div className="flex items-start gap-2">
                <Link to={projectLink(p, user?.role)} className="min-w-0 flex-1 truncate text-base font-semibold text-text no-underline hover:text-accent-soft">
                  {p.name}
                </Link>
                <StateBadge state={p.state} />
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
                <span className="kt-badge">{MODE_LABEL[p.mode]}</span>
                <span>
                  {p.source_lang.toUpperCase()} to {p.dub_lang.toUpperCase()}
                </span>
                <span>{p.segments} lines</span>
              </div>
              <div>
                <ProgressBar value={p.segments ? p.approved / p.segments : 0} label="Approved lines" />
                <div className="mt-1 flex justify-between text-xs text-faint">
                  <span>
                    {p.approved}/{p.segments} approved
                  </span>
                  <span>{ago(p.updated_at)}</span>
                </div>
              </div>
              {p.job?.error && p.state === 'failed' && <div className="truncate text-xs text-danger" title={p.job.error}>{p.job.error}</div>}
              {isStaff && (
                <div className="mt-auto flex justify-end">
                  <Button variant="ghost" size="sm" aria-label={`Delete ${p.name}`} onClick={() => del(p)}>
                    <Trash2 size={14} />
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      {data && data.items.length > 0 && view === 'list' && (
        <div className="kt-card overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-s4 text-xs text-muted">
                <th className="p-3">Name</th>
                <th className="p-3">State</th>
                <th className="p-3">Mode</th>
                <th className="p-3">Languages</th>
                <th className="p-3">Progress</th>
                <th className="p-3">Updated</th>
                {isStaff && <th className="p-3"><span className="sr-only">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {data.items.map((p) => (
                <tr key={p.id} className="border-b border-s3 hover:bg-s3">
                  <td className="p-3">
                    <Link to={projectLink(p, user?.role)} className="font-medium text-text no-underline hover:text-accent-soft">
                      {p.name}
                    </Link>
                  </td>
                  <td className="p-3">
                    <StateBadge state={p.state} />
                  </td>
                  <td className="p-3">{MODE_LABEL[p.mode]}</td>
                  <td className="p-3">
                    {p.source_lang} to {p.dub_lang}
                  </td>
                  <td className="w-40 p-3">
                    <ProgressBar value={p.segments ? p.approved / p.segments : 0} label="Approved lines" />
                  </td>
                  <td className="p-3 text-muted">{ago(p.updated_at)}</td>
                  {isStaff && (
                    <td className="w-12 p-3 text-right">
                      <Button variant="ghost" size="sm" aria-label={`Delete ${p.name}`} title="Delete project" onClick={() => del(p)}>
                        <Trash2 size={14} />
                      </Button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && data.total > data.page_size && (
        <div className="mt-4 flex items-center justify-center gap-3">
          <Button disabled={page <= 1} onClick={() => setPage(page - 1)}>
            Previous
          </Button>
          <span className="text-muted">
            Page {page} of {pages}
          </span>
          <Button disabled={page >= pages} onClick={() => setPage(page + 1)}>
            Next
          </Button>
        </div>
      )}
    </div>
  )
}
