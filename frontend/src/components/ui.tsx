import { forwardRef, useEffect, useId, useRef, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { Loader2, X } from 'lucide-react'
import { keysFor, useKeymap } from '../keyboard/keymap'
import { formatKeys } from '../keyboard/shortcuts'

/** Tooltip text with the action's current shortcut, e.g. "Play / pause (Space)". */
export function useTip(label: string, action?: string): { title: string; 'aria-keyshortcuts'?: string } {
  useKeymap() // re-render when the keymap changes
  if (!action) return { title: label }
  const keys = keysFor(action)
  return {
    title: keys.length ? `${label} (${formatKeys(keys.slice(0, 2))})` : label,
    'aria-keyshortcuts': keys[0]?.replace(/\+/g, '+'),
  }
}

interface BtnProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'danger' | 'ghost' | 'default'
  size?: 'sm' | 'md'
  icon?: boolean
  /** shortcut action id: its keys are shown in the tooltip */
  action?: string
  busy?: boolean
}
export const Button = forwardRef<HTMLButtonElement, BtnProps>(function Button(
  { variant = 'default', size = 'md', icon, action, busy, className = '', children, title, disabled, ...rest },
  ref,
) {
  const tip = useTip(title ?? (rest['aria-label'] as string) ?? '', action)
  return (
    <button
      ref={ref}
      type="button"
      {...rest}
      {...(tip.title ? tip : {})}
      disabled={disabled || busy}
      className={`kt-btn ${variant === 'default' ? '' : variant} ${size === 'sm' ? 'sm' : ''} ${icon ? 'icon' : ''} ${className}`}
    >
      {busy ? <Loader2 size={14} className="animate-spin" aria-hidden /> : null}
      {children}
    </button>
  )
})

export const Skeleton = ({ className = '', style }: { className?: string; style?: React.CSSProperties }) => (
  <div className={`kt-skeleton ${className}`} style={style} aria-hidden />
)

export function Empty({ icon, title, children, action }: { icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-12 text-center">
      {icon && <div className="text-faint">{icon}</div>}
      <h3 className="m-0 text-base font-semibold">{title}</h3>
      {children && <p className="m-0 max-w-md text-muted">{children}</p>}
      {action}
    </div>
  )
}

export function Spinner({ label = 'Loading' }: { label?: string }) {
  return (
    <span role="status" className="inline-flex items-center gap-2 text-muted">
      <Loader2 size={16} className="animate-spin" aria-hidden />
      <span>{label}</span>
    </span>
  )
}

export function ErrorNote({ error, retry }: { error: string; retry?: () => void }) {
  return (
    <div className="kt-card m-4 flex items-center gap-3 border-danger p-4" role="alert">
      <span className="flex-1 text-danger">{error}</span>
      {retry && (
        <Button size="sm" onClick={retry}>
          Try again
        </Button>
      )}
    </div>
  )
}

export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { id: T; label: string; badge?: ReactNode }[]
  value: T
  onChange: (t: T) => void
  label: string
}) {
  const id = useId()
  return (
    <div className="kt-tabs" role="tablist" aria-label={label}>
      {tabs.map((t) => (
        <button
          key={t.id}
          role="tab"
          id={`${id}-${t.id}`}
          aria-selected={value === t.id}
          tabIndex={value === t.id ? 0 : -1}
          className="kt-tab"
          onClick={() => onChange(t.id)}
          onKeyDown={(e) => {
            const i = tabs.findIndex((x) => x.id === value)
            if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
              const n = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length]
              onChange(n.id)
              e.preventDefault()
              requestAnimationFrame(() => document.getElementById(`${id}-${n.id}`)?.focus())
            }
          }}
        >
          {t.label}
          {t.badge}
        </button>
      ))}
    </div>
  )
}

export function Modal({
  title,
  onClose,
  children,
  width = 560,
  footer,
}: {
  title: string
  onClose: () => void
  children: ReactNode
  width?: number
  footer?: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  const tid = useId()
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null
    const first = ref.current?.querySelector<HTMLElement>('[autofocus], input, textarea, select, button.primary') ?? ref.current
    first?.focus()
    return () => prev?.focus?.()
  }, [])
  return (
    <div className="fixed inset-0 z-[80] grid place-items-center bg-black/60 p-3" data-scope="dialog" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby={tid}
        tabIndex={-1}
        className="kt-card flex max-h-[90vh] w-full flex-col"
        style={{ maxWidth: width, boxShadow: 'var(--kt-shadow)' }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            onClose()
          }
          if (e.key === 'Tab' && ref.current) {
            const f = [...ref.current.querySelectorAll<HTMLElement>('a[href],button:not(:disabled),input:not(:disabled),select,textarea,[tabindex]:not([tabindex="-1"])')]
            if (!f.length) return
            const first = f[0],
              last = f[f.length - 1]
            if (e.shiftKey && document.activeElement === first) {
              last.focus()
              e.preventDefault()
            } else if (!e.shiftKey && document.activeElement === last) {
              first.focus()
              e.preventDefault()
            }
          }
        }}
      >
        <div className="flex items-center justify-between border-b border-s4 px-5 py-3">
          <h2 id={tid} className="m-0 text-base font-semibold">
            {title}
          </h2>
          <Button variant="ghost" icon size="sm" aria-label="Close" onClick={onClose}>
            <X size={16} />
          </Button>
        </div>
        <div className="overflow-auto p-5">{children}</div>
        {footer && <div className="flex justify-end gap-2 border-t border-s4 px-5 py-3">{footer}</div>}
      </div>
    </div>
  )
}

export function Field({ label, children, hint, htmlFor }: { label: string; children: ReactNode; hint?: ReactNode; htmlFor?: string }) {
  return (
    <div className="mb-3">
      <label className="kt-label" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
      {hint && <div className="mt-1 text-xs text-faint">{hint}</div>}
    </div>
  )
}

export const Kbd = ({ children }: { children: ReactNode }) => <kbd className="kt-kbd">{children}</kbd>

/* ---- status helpers ---- */
const STATE_TONE: Record<string, string> = {
  created: '',
  processing: 'info',
  in_review: 'warn',
  qc_blocked: 'bad',
  exported: 'ok',
  failed: 'bad',
  cancelled: '',
}
const STATE_LABEL: Record<string, string> = {
  created: 'Created',
  processing: 'Processing',
  in_review: 'In review',
  qc_blocked: 'QC blocked',
  exported: 'Exported',
  failed: 'Failed',
  cancelled: 'Cancelled',
}
export const StateBadge = ({ state }: { state: string }) => <span className={`kt-badge ${STATE_TONE[state] ?? ''}`}>{STATE_LABEL[state] ?? state}</span>

const SEG_TONE: Record<string, string> = {
  approved: 'ok',
  audio_rendered: 'ok',
  in_review: 'info',
  translated: '',
  draft: '',
  needs_review: 'warn',
  changes_requested: 'bad',
  rejected: 'bad',
}
export const SegStatusBadge = ({ status }: { status: string }) => (
  <span className={`kt-badge ${SEG_TONE[status] ?? ''}`}>{status.replace(/_/g, ' ')}</span>
)

export const MODE_LABEL: Record<string, string> = {
  ai_only: 'AI only',
  ai_plus_linguist: 'AI + linguist',
  full_linguist: 'Full linguist',
}

export function ProgressBar({ value, label }: { value: number; label?: string }) {
  const v = Math.max(0, Math.min(1, value))
  return (
    <div role="progressbar" aria-valuenow={Math.round(v * 100)} aria-valuemin={0} aria-valuemax={100} aria-label={label} className="h-1.5 overflow-hidden rounded-full bg-s4">
      <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${v * 100}%` }} />
    </div>
  )
}

export const BAND_COLOR: Record<string, string> = { green: 'var(--kt-success)', amber: 'var(--kt-warn)', red: 'var(--kt-danger)', none: 'var(--kt-s5)' }

/** Fit meter: estimated or measured length against the slot, coloured by band. */
export function FitMeter({ band, est, slot, measured, compact }: { band: string; est: number; slot: number; measured?: number; compact?: boolean }) {
  const ref = measured || est
  const ratio = slot > 0 && ref > 0 ? ref / slot : 0
  const w = Math.min(1.6, ratio) / 1.6
  const label = band === 'none' ? 'No fit data yet' : `${band === 'green' ? 'Fits' : band === 'amber' ? 'Tight: needs a speed-up' : 'Too long or too short'}: ${(ref / 1000).toFixed(1)} s in a ${(slot / 1000).toFixed(1)} s slot`
  return (
    <div className={compact ? 'w-14' : 'w-full'} role="img" aria-label={label} title={label}>
      <div className="relative h-1.5 overflow-hidden rounded-full bg-s4">
        <div className="absolute inset-y-0 left-0 rounded-full" style={{ width: `${w * 100}%`, background: BAND_COLOR[band] ?? BAND_COLOR.none }} />
        <div className="absolute inset-y-[-2px] w-px bg-text/70" style={{ left: `${(1 / 1.6) * 100}%` }} />
      </div>
    </div>
  )
}
