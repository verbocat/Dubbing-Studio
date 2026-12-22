import { useState } from 'react'
import { Plus, Power } from 'lucide-react'
import { api } from '../lib/api'
import { serviceLabel } from '../lib/brand'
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
  health: { kind: string; name: string; label?: string; ok: boolean; detail?: string }[]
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
        <h2 className="mt-0 text-base font-semibold">Service health</h2>
        <ul className="m-0 list-none p-0">
          {data.health.map((h) => (
            <li key={h.kind} className="flex flex-wrap items-center gap-3 border-b border-s3 py-2">
              <span className={`kt-badge ${h.ok ? 'ok' : 'bad'}`}>{h.ok ? 'healthy' : 'problem'}</span>
              <strong className="w-28">{h.kind}</strong>
              <span>{h.label ?? serviceLabel(h.name)}</span>
              <span className="text-xs text-muted">{h.detail}</span>
              <span className="ml-auto text-xs text-faint">available: {data.kinds.find((k) => k.kind === h.kind)?.available.map(serviceLabel).join(', ')}</span>
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}

interface Usage {
  by_connector: { connector: string; label?: string; calls: number; cost_usd: number; avg_latency_ms: number }[]
  by_status: Record<string, number>
  by_day: { day: string; cost_usd: number; calls: number }[]
  by_project: { project_id: string; name?: string; cost_usd: number }[]
  total_usd?: number
  today_usd?: number
  budget: { daily: number; project: number; spent_today: number }
}

const dayLabel = (day: string, long = false) =>
  new Date(`${day}T00:00:00`).toLocaleDateString(undefined, long ? { weekday: 'short', day: 'numeric', month: 'short' } : { day: 'numeric', month: 'short' })

const axisUsd = (t: number) => (t === 0 ? '$0' : t >= 10 ? `$${t.toFixed(0)}` : `$${t.toFixed(2)}`)

/** "Nice" top of the y axis so the gridlines land on round amounts. */
function niceMax(v: number): number {
  if (v <= 0) return 1
  const p = 10 ** Math.floor(Math.log10(v))
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p
  return 10 * p
}

function CostChart({ days }: { days: Usage['by_day'] }) {
  const [hover, setHover] = useState<number | null>(null)
  const top = niceMax(Math.max(0, ...days.map((d) => d.cost_usd)))
  const ticks = [top, top / 2, 0]
  const every = Math.max(1, Math.ceil(days.length / 10)) // at most about 10 date labels under the bars
  const h = hover !== null ? days[hover] : null
  return (
    <div className="pt-3">
      <div className="flex gap-2">
        <div className="relative h-40 w-14 shrink-0 text-right text-xs text-faint" aria-hidden>
          {ticks.map((t, i) => (
            <span key={i} className="absolute right-0 -translate-y-1/2" style={{ top: `${(i / (ticks.length - 1)) * 100}%` }}>
              {axisUsd(t)}
            </span>
          ))}
        </div>
        <div className="relative h-40 flex-1" role="img" aria-label={`Bar chart of cost per day, highest ${usd(Math.max(0, ...days.map((d) => d.cost_usd)))}`}>
          {ticks.map((_, i) => (
            <div key={i} className="absolute inset-x-0 border-t border-s4" style={{ top: `${(i / (ticks.length - 1)) * 100}%` }} aria-hidden />
          ))}
          <div className="absolute inset-0 flex items-end" onMouseLeave={() => setHover(null)}>
            {days.map((d, i) => (
              <div
                key={d.day}
                data-testid="cost-bar"
                className="flex h-full flex-1 cursor-default flex-col justify-end px-[1px]"
                onMouseEnter={() => setHover(i)}
                title={`${dayLabel(d.day, true)}: ${usd(d.cost_usd)} (${d.calls} calls)`}
              >
                <div
                  className={`w-full rounded-t ${hover === i ? 'bg-accent-soft' : 'bg-accent'}`}
                  style={{ height: `${(d.cost_usd / top) * 100}%`, minHeight: d.cost_usd > 0 ? 2 : 0 }}
                />
              </div>
            ))}
          </div>
          {h && hover !== null && (
            <div
              className={`pointer-events-none absolute top-0 z-10 whitespace-nowrap rounded border border-s4 bg-s2 px-2 py-1 text-xs shadow ${
                hover / days.length > 0.75 ? '-translate-x-full' : hover / days.length < 0.25 ? '' : '-translate-x-1/2'
              }`}
              style={{ left: `${((hover + 0.5) / days.length) * 100}%` }}
            >
              <div className="font-medium">{dayLabel(h.day, true)}</div>
              <div>
                {usd(h.cost_usd)} <span className="text-faint">· {h.calls} calls</span>
              </div>
            </div>
          )}
        </div>
      </div>
      <div className="ml-16 flex text-xs text-faint" aria-hidden>
        {days.map((d, i) => (
          <span key={d.day} className="flex-1 overflow-visible whitespace-nowrap text-center">
            {i % every === 0 || i === days.length - 1 ? dayLabel(d.day) : ''}
          </span>
        ))}
      </div>
      <table className="sr-only">
        <caption>Cost per day</caption>
        <tbody>
          {days.map((d) => (
            <tr key={d.day}>
              <th>{d.day}</th>
              <td>{usd(d.cost_usd)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function UsageTab() {
  const [days, setDays] = useState(14)
  const { data, error, reload } = useFetch<Usage>('/admin/usage', { days, tz_offset_min: -new Date().getTimezoneOffset() })
  if (error) return <ErrorNote error={error} retry={reload} />
  if (!data) return <Skeleton className="h-40" />
  const total = data.total_usd ?? data.by_day.reduce((a, d) => a + d.cost_usd, 0)
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <label htmlFor="u-days">Period</label>
        <select id="u-days" className="kt-select !w-36" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {[7, 14, 30, 90].map((d) => (
            <option key={d} value={d}>
              Last {d} days
            </option>
          ))}
        </select>
        <span className="text-muted" title="The daily cap counts the last 24 hours, not the calendar day.">
          Last 24 hours {usd(data.budget.spent_today)} of {usd(data.budget.daily)} cap
        </span>
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="kt-card p-4">
          <div className="text-xs text-muted">Total in period</div>
          <div className="text-xl font-semibold">{usd(total)}</div>
        </div>
        <div className="kt-card p-4">
          <div className="text-xs text-muted">Today (since midnight)</div>
          <div className="text-xl font-semibold">{usd(data.today_usd ?? 0)}</div>
        </div>
        <div className="kt-card p-4">
          <div className="text-xs text-muted">Calls in period</div>
          <div className="text-xl font-semibold">{data.by_connector.reduce((a, c) => a + c.calls, 0)}</div>
        </div>
      </div>
      <section className="kt-card p-4" aria-label="Cost per day">
        <h2 className="mt-0 text-base font-semibold">Cost per day</h2>
        {!data.by_day.length || total <= 0 ? <p className="text-muted">No spend in this period.</p> : <CostChart days={data.by_day} />}
      </section>
      <section className="kt-card overflow-x-auto">
        <table className="w-full border-collapse text-left">
          <caption className="p-3 text-left text-base font-semibold">By service</caption>
          <thead>
            <tr className="border-b border-s4 text-xs text-muted">
              <th className="p-3">Service</th>
              <th className="p-3">Calls</th>
              <th className="p-3">Cost</th>
              <th className="p-3">Average time</th>
            </tr>
          </thead>
          <tbody>
            {data.by_connector.map((c) => (
              <tr key={c.connector} className="border-b border-s3">
                <td className="p-3">{c.label ?? serviceLabel(c.connector)}</td>
                <td className="p-3">{c.calls}</td>
                <td className="p-3">{usd(c.cost_usd)}</td>
                <td className="p-3">{c.avg_latency_ms} ms</td>
              </tr>
            ))}
          </tbody>
          {data.by_connector.length > 0 && (
            <tfoot>
              <tr className="font-semibold">
                <td className="p-3">Total</td>
                <td className="p-3">{data.by_connector.reduce((a, c) => a + c.calls, 0)}</td>
                <td className="p-3">{usd(total)}</td>
                <td className="p-3" />
              </tr>
            </tfoot>
          )}
        </table>
        {!data.by_connector.length && <Empty title="No calls yet" />}
      </section>
      {data.by_project.length > 0 && (
        <section className="kt-card overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <caption className="p-3 text-left text-base font-semibold">By project</caption>
            <tbody>
              {data.by_project.map((p) => (
                <tr key={p.project_id} className="border-b border-s3">
                  <td className="p-3">{p.name || <span className="text-faint">(deleted project)</span>}</td>
                  <td className="p-3 text-right">{usd(p.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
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
  data?: Record<string, unknown>
  who?: string
  who_email?: string
  project_name?: string
  target_name?: string
  created_at: string
}

const when = (iso: string) => new Date(iso.endsWith('Z') || /[+-]\d\d:\d\d$/.test(iso) ? iso : iso + 'Z').toLocaleString()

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
            <thead>
              <tr className="border-b border-s4 text-xs text-muted">
                <th className="p-2">When</th>
                <th className="p-2">Who</th>
                <th className="p-2">Action</th>
                <th className="p-2">Project</th>
                <th className="p-2">What changed</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((r) => (
                <tr key={r.id} className="border-b border-s3 align-top">
                  <td className="whitespace-nowrap p-2 text-muted" title={when(r.created_at)}>
                    {ago(r.created_at)}
                  </td>
                  <td className="p-2" title={r.who_email || undefined}>
                    {r.who ?? r.user_id ?? 'System'}
                  </td>
                  <td className="p-2 font-medium">{r.action}</td>
                  <td className="p-2">{r.project_name || ''}</td>
                  <td className="p-2">
                    <div>
                      {r.target_name || ''}
                      {typeof r.data?.voice_name === 'string' && <span className="text-muted"> → {r.data.voice_name}</span>}
                    </div>
                    {r.target && <div className="mono text-xs text-faint" title="Internal id of the changed item">{r.target}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!data.items.length && <Empty title="No audit entries" />}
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
          { id: 'connectors', label: 'Services and budget' },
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
