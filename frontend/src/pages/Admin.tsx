import { useState } from 'react'
import { Plus, Power } from 'lucide-react'
import { api } from '../lib/api'
import { useFetch } from '../lib/hooks'
import type { Page, Role, User } from '../lib/types'
import { Button, Empty, ErrorNote, Field, Modal, Skeleton, Tabs } from '../components/ui'
import { ago, usd } from '../lib/format'
import { confirm, toast } from '../state/ui'
import { useAuth } from '../state/auth'

type Tab = 'users' | 'connectors' | 'usage' | 'audit'
const ROLES: Role[] = ['admin', 'coordinator', 'linguist', 'viewer']

function Users() {
  const { user: me } = useAuth()
  const isAdmin = me?.role === 'admin'
  const { data, error, loading, reload } = useFetch<Page<User>>('/admin/users', { page_size: 100 })
  const [open, setOpen] = useState(false)
  const [f, setF] = useState({ email: '', name: '', role: 'linguist', password: '' })
  const [busy, setBusy] = useState(false)
  const patch = async (u: User, b: Record<string, unknown>) => {
    if (await api.patch(`/admin/users/${u.id}`, b).catch(() => null)) reload()
  }
  const create = async () => {
    setBusy(true)
    const r = await api.post('/admin/users', f).catch(() => null)
    setBusy(false)
    if (r) {
      toast.success('User created.')
      setOpen(false)
      setF({ email: '', name: '', role: 'linguist', password: '' })
      reload()
    }
  }
  return (
    <div>
      <div className="mb-3 flex items-center">
        <span className="flex-1 text-muted">{data?.total ?? 0} users</span>
        {isAdmin && (
          <Button variant="primary" onClick={() => setOpen(true)}>
            <Plus size={14} /> Add user
          </Button>
        )}
      </div>
      {error && <ErrorNote error={error} retry={reload} />}
      {loading && !data && <Skeleton className="h-32" />}
      {data && (
        <div className="kt-card overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-s4 text-xs text-muted">
                <th className="p-3">Name</th>
                <th className="p-3">Email</th>
                <th className="p-3">Role</th>
                <th className="p-3">Active</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((u) => (
                <tr key={u.id} className="border-b border-s3">
                  <td className="p-3">{u.name || '-'}</td>
                  <td className="p-3">{u.email}</td>
                  <td className="p-3">
                    <select className="kt-select !w-36" aria-label={`Role of ${u.email}`} disabled={!isAdmin || u.id === me?.id} value={u.role} onChange={(e) => patch(u, { role: e.target.value })}>
                      {ROLES.map((r) => (
                        <option key={r}>{r}</option>
                      ))}
                    </select>
                  </td>
                  <td className="p-3">
                    <label className="flex items-center gap-2">
                      <input type="checkbox" checked={u.active} disabled={!isAdmin || u.id === me?.id} onChange={(e) => patch(u, { active: e.target.checked })} />
                      {u.active ? 'Active' : 'Disabled'}
                    </label>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open && (
        <Modal
          title="Add user"
          onClose={() => setOpen(false)}
          footer={
            <>
              <Button onClick={() => setOpen(false)}>Cancel</Button>
              <Button variant="primary" busy={busy} disabled={!f.email || !f.password} onClick={create}>
                Create
              </Button>
            </>
          }
        >
          <Field label="Email" htmlFor="u-e">
            <input id="u-e" type="email" className="kt-input" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} />
          </Field>
          <Field label="Name" htmlFor="u-n">
            <input id="u-n" className="kt-input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
          </Field>
          <Field label="Role" htmlFor="u-r">
            <select id="u-r" className="kt-select" value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>
              {ROLES.map((r) => (
                <option key={r}>{r}</option>
              ))}
            </select>
          </Field>
          <Field label="Temporary password" htmlFor="u-p" hint="At least 10 characters with a capital letter and a digit.">
            <input id="u-p" type="password" autoComplete="new-password" className="kt-input" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} />
          </Field>
        </Modal>
      )}
    </div>
  )
}

interface Conn {
  health: { kind: string; name: string; ok: boolean; detail?: string }[]
  kinds: { kind: string; active: string; available: string[] }[]
  runtime: { daily_budget_usd: number; project_budget_usd: number; kill_switch: boolean; workspace_consent: boolean }
  spend_today: number
}

function Connectors() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const { data, error, reload } = useFetch<Conn>('/admin/connectors')
  const [daily, setDaily] = useState<number | null>(null)
  const [proj, setProj] = useState<number | null>(null)
  if (error) return <ErrorNote error={error} retry={reload} />
  if (!data) return <Skeleton className="h-40" />
  const rt = data.runtime
  const save = async (b: Record<string, unknown>) => {
    if (await api.patch('/admin/runtime', b).catch(() => null)) {
      toast.success('Saved.')
      reload()
    }
  }
  return (
    <div className="space-y-4">
      <section className={`kt-card flex flex-wrap items-center gap-3 p-4 ${rt.kill_switch ? 'border-danger' : ''}`}>
        <Power className={rt.kill_switch ? 'text-danger' : 'text-success'} aria-hidden />
        <div className="flex-1">
          <strong>Kill switch is {rt.kill_switch ? 'ON' : 'off'}</strong>
          <div className="text-muted">{rt.kill_switch ? 'All paid services are blocked.' : 'Turn it on to stop every paid service call at once.'}</div>
        </div>
        {isAdmin && (
          <Button
            variant={rt.kill_switch ? 'primary' : 'danger'}
            onClick={async () => {
              if (!rt.kill_switch && !(await confirm({ title: 'Turn the kill switch on?', body: 'Every paid service call will be refused until you turn it off again. Running jobs will fail.', confirmLabel: 'Turn on', danger: true }))) return
              await save({ kill_switch: !rt.kill_switch })
            }}
          >
            {rt.kill_switch ? 'Turn off' : 'Turn on'}
          </Button>
        )}
      </section>
      <section className="kt-card p-4">
        <h2 className="mt-0 text-base font-semibold">Budget caps</h2>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label={`Daily cap (spent today ${usd(data.spend_today)})`} htmlFor="b-d">
            <input id="b-d" type="number" min="0" step="1" className="kt-input" disabled={!isAdmin} value={daily ?? rt.daily_budget_usd} onChange={(e) => setDaily(Number(e.target.value))} />
          </Field>
          <Field label="Per-project cap" htmlFor="b-p">
            <input id="b-p" type="number" min="0" step="1" className="kt-input" disabled={!isAdmin} value={proj ?? rt.project_budget_usd} onChange={(e) => setProj(Number(e.target.value))} />
          </Field>
          <div className="flex items-end pb-3">
            <Button disabled={!isAdmin || (daily === null && proj === null)} onClick={() => save({ daily_budget_usd: daily ?? rt.daily_budget_usd, project_budget_usd: proj ?? rt.project_budget_usd })}>
              Save caps
            </Button>
          </div>
        </div>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={rt.workspace_consent} disabled={!isAdmin} onChange={(e) => save({ workspace_consent: e.target.checked })} />
          Workspace agrees to send media to outside services
        </label>
      </section>
      <section className="kt-card p-4">
        <h2 className="mt-0 text-base font-semibold">Connector health</h2>
        <ul className="m-0 list-none p-0">
          {data.health.map((h) => (
            <li key={h.kind} className="flex flex-wrap items-center gap-3 border-b border-s3 py-2">
              <span className={`kt-badge ${h.ok ? 'ok' : 'bad'}`}>{h.ok ? 'healthy' : 'problem'}</span>
              <strong className="w-28">{h.kind}</strong>
              <span>{h.name}</span>
              <span className="text-xs text-muted">{h.detail}</span>
              <span className="ml-auto text-xs text-faint">available: {data.kinds.find((k) => k.kind === h.kind)?.available.join(', ')}</span>
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}

interface Usage {
  by_connector: { connector: string; calls: number; cost_usd: number; avg_latency_ms: number }[]
  by_status: Record<string, number>
  by_day: { day: string; cost_usd: number }[]
  by_project: { project_id: string; cost_usd: number }[]
  budget: { daily: number; project: number; spent_today: number }
}

function UsageTab() {
  const [days, setDays] = useState(14)
  const { data, error, reload } = useFetch<Usage>('/admin/usage', { days })
  if (error) return <ErrorNote error={error} retry={reload} />
  if (!data) return <Skeleton className="h-40" />
  const max = Math.max(0.0001, ...data.by_day.map((d) => d.cost_usd))
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <label htmlFor="u-days">Period</label>
        <select id="u-days" className="kt-select !w-36" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {[7, 14, 30, 90].map((d) => (
            <option key={d} value={d}>
              Last {d} days
            </option>
          ))}
        </select>
        <span className="text-muted">
          Today {usd(data.budget.spent_today)} of {usd(data.budget.daily)} cap
        </span>
      </div>
      <section className="kt-card p-4" aria-label="Cost per day">
        <h2 className="mt-0 text-base font-semibold">Cost per day</h2>
        {!data.by_day.length ? (
          <p className="text-muted">No spend in this period.</p>
        ) : (
          <div className="flex h-32 items-end gap-1" role="img" aria-label="Bar chart of cost per day">
            {data.by_day.map((d) => (
              <div key={d.day} className="flex-1" title={`${d.day}: ${usd(d.cost_usd)}`}>
                <div className="rounded-t bg-accent" style={{ height: `${(d.cost_usd / max) * 100}%`, minHeight: 2 }} />
              </div>
            ))}
          </div>
        )}
      </section>
      <section className="kt-card overflow-x-auto">
        <table className="w-full border-collapse text-left">
          <caption className="p-3 text-left text-base font-semibold">By connector</caption>
          <thead>
            <tr className="border-b border-s4 text-xs text-muted">
              <th className="p-3">Connector</th>
              <th className="p-3">Calls</th>
              <th className="p-3">Cost</th>
              <th className="p-3">Average time</th>
            </tr>
          </thead>
          <tbody>
            {data.by_connector.map((c) => (
              <tr key={c.connector} className="border-b border-s3">
                <td className="p-3">{c.connector}</td>
                <td className="p-3">{c.calls}</td>
                <td className="p-3">{usd(c.cost_usd)}</td>
                <td className="p-3">{c.avg_latency_ms} ms</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!data.by_connector.length && <Empty title="No calls yet" />}
      </section>
      <section className="kt-card p-4">
        <h2 className="mt-0 text-base font-semibold">Call outcomes</h2>
        <div className="flex flex-wrap gap-2">
          {Object.entries(data.by_status).map(([k, v]) => (
            <span key={k} className={`kt-badge ${k === 'ok' ? 'ok' : 'warn'}`}>
              {k}: {v}
            </span>
          ))}
        </div>
      </section>
    </div>
  )
}

interface AuditRow {
  id: number
  user_id: string | null
  action: string
  project_id: string | null
  target: string | null
  created_at: string
}
function Audit() {
  const [page, setPage] = useState(1)
  const [action, setAction] = useState('')
  const { data, error, reload } = useFetch<Page<AuditRow>>('/admin/audit', { page, action, page_size: 50 })
  if (error) return <ErrorNote error={error} retry={reload} />
  return (
    <div>
      <input className="kt-input mb-3 sm:max-w-xs" aria-label="Filter by action prefix" placeholder="Filter, for example project." value={action} onChange={(e) => (setAction(e.target.value), setPage(1))} />
      {!data ? (
        <Skeleton className="h-40" />
      ) : (
        <div className="kt-card overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <tbody>
              {data.items.map((r) => (
                <tr key={r.id} className="border-b border-s3">
                  <td className="p-2 text-muted">{ago(r.created_at)}</td>
                  <td className="p-2 font-medium">{r.action}</td>
                  <td className="mono p-2 text-xs text-faint">{r.target ?? r.project_id ?? ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > 50 && (
        <div className="mt-3 flex items-center justify-center gap-3">
          <Button disabled={page <= 1} onClick={() => setPage(page - 1)}>
            Previous
          </Button>
          <span>Page {page}</span>
          <Button disabled={page * 50 >= data.total} onClick={() => setPage(page + 1)}>
            Next
          </Button>
        </div>
      )}
    </div>
  )
}

export default function Admin() {
  const { user } = useAuth()
  const [tab, setTab] = useState<Tab>('users')
  if (user && !['admin', 'coordinator'].includes(user.role)) return <div className="p-6">This area is for coordinators and admins.</div>
  return (
    <div className="mx-auto max-w-5xl p-4 sm:p-6">
      <h1 className="mt-0 font-display text-2xl font-semibold">Admin</h1>
      <Tabs<Tab>
        label="Admin sections"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: 'users', label: 'Users and roles' },
          { id: 'connectors', label: 'Connectors and budget' },
          { id: 'usage', label: 'Usage and cost' },
          ...(user?.role === 'admin' ? [{ id: 'audit' as Tab, label: 'Audit log' }] : []),
        ]}
      />
      <div className="pt-4">
        {tab === 'users' && <Users />}
        {tab === 'connectors' && <Connectors />}
        {tab === 'usage' && <UsageTab />}
        {tab === 'audit' && <Audit />}
      </div>
    </div>
  )
}
