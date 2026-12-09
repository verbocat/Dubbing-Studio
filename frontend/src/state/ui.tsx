import { useEffect, useRef, useSyncExternalStore, type ReactNode } from 'react'
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-react'

/* ---------------- toasts ---------------- */
export type ToastKind = 'success' | 'error' | 'info' | 'warn'
export interface ToastItem {
  id: number
  kind: ToastKind
  text: string
  action?: { label: string; run: () => void }
}
let toasts: ToastItem[] = []
let nextId = 1
const toastSubs = new Set<() => void>()
const emitToasts = () => toastSubs.forEach((f) => f())

export function pushToast(kind: ToastKind, text: string, action?: ToastItem['action'], ms = 5000) {
  // collapse identical consecutive errors so a failing poll cannot flood the screen
  if (toasts.some((t) => t.text === text && t.kind === kind)) return
  const id = nextId++
  toasts = [...toasts.slice(-3), { id, kind, text, action }]
  emitToasts()
  if (ms > 0) setTimeout(() => dismissToast(id), ms)
}
export function dismissToast(id: number) {
  toasts = toasts.filter((t) => t.id !== id)
  emitToasts()
}
export const toast = {
  success: (t: string) => pushToast('success', t),
  error: (t: string, action?: ToastItem['action']) => pushToast('error', t, action, 8000),
  info: (t: string) => pushToast('info', t),
  warn: (t: string) => pushToast('warn', t, undefined, 7000),
}
export const resetToasts = () => {
  toasts = []
  emitToasts()
}

/* ---------------- confirm / prompt dialogs ---------------- */
export interface ConfirmReq {
  id: number
  title: string
  body?: ReactNode
  confirmLabel: string
  danger: boolean
  /** if set, shows a text box and resolves with its value */
  input?: { label: string; placeholder?: string; required?: boolean; initial?: string }
  resolve: (v: { ok: boolean; value: string }) => void
}
let confirms: ConfirmReq[] = []
const confirmSubs = new Set<() => void>()

export function confirmDialog(o: {
  title: string
  body?: ReactNode
  confirmLabel?: string
  danger?: boolean
  input?: ConfirmReq['input']
}): Promise<{ ok: boolean; value: string }> {
  return new Promise((resolve) => {
    confirms = [
      ...confirms,
      { id: nextId++, title: o.title, body: o.body, confirmLabel: o.confirmLabel ?? 'Confirm', danger: !!o.danger, input: o.input, resolve },
    ]
    confirmSubs.forEach((f) => f())
  })
}
export const confirm = async (o: Omit<Parameters<typeof confirmDialog>[0], 'input'>) => (await confirmDialog(o)).ok
export const promptText = async (o: Parameters<typeof confirmDialog>[0]) => {
  const r = await confirmDialog(o)
  return r.ok ? r.value : null
}
function settle(id: number, ok: boolean, value: string) {
  const c = confirms.find((x) => x.id === id)
  confirms = confirms.filter((x) => x.id !== id)
  confirmSubs.forEach((f) => f())
  c?.resolve({ ok, value })
}

const subToasts = (f: () => void) => {
  toastSubs.add(f)
  return () => void toastSubs.delete(f)
}
const subConfirms = (f: () => void) => {
  confirmSubs.add(f)
  return () => void confirmSubs.delete(f)
}

const ICON = { success: CheckCircle2, error: XCircle, info: Info, warn: AlertTriangle }
const TONE = { success: 'text-success', error: 'text-danger', info: 'text-accent-soft', warn: 'text-warn' }

function ConfirmModal({ c }: { c: ConfirmReq }) {
  const ref = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null
    ;(inputRef.current ?? ref.current?.querySelector<HTMLElement>('button.primary, button.danger'))?.focus()
    return () => prev?.focus?.()
  }, [])
  const submit = () => {
    const v = inputRef.current?.value ?? ''
    if (c.input?.required && v.trim().length < 1) return
    settle(c.id, true, v)
  }
  return (
    <div className="fixed inset-0 z-[90] grid place-items-center bg-black/60 p-4" data-scope="dialog" role="presentation">
      <div
        ref={ref}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={`cf-t-${c.id}`}
        className="kt-card w-full max-w-md p-5 shadow-2xl"
        style={{ boxShadow: 'var(--kt-shadow)' }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            settle(c.id, false, '')
          }
          if (e.key === 'Enter' && (e.target as HTMLElement).tagName === 'INPUT') submit()
        }}
      >
        <h2 id={`cf-t-${c.id}`} className="m-0 mb-2 text-base font-semibold">
          {c.title}
        </h2>
        {c.body && <div className="mb-3 text-muted">{c.body}</div>}
        {c.input && (
          <div className="mb-3">
            <label className="kt-label" htmlFor={`cf-i-${c.id}`}>
              {c.input.label}
            </label>
            <input id={`cf-i-${c.id}`} ref={inputRef} className="kt-input" placeholder={c.input.placeholder} defaultValue={c.input.initial ?? ''} />
          </div>
        )}
        <div className="flex justify-end gap-2">
          <button className="kt-btn" onClick={() => settle(c.id, false, '')}>
            Cancel
          </button>
          <button className={`kt-btn ${c.danger ? 'danger' : 'primary'}`} onClick={submit}>
            {c.confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

/** Mount once near the root. */
export function UiHost() {
  const ts = useSyncExternalStore(subToasts, () => toasts)
  const cs = useSyncExternalStore(subConfirms, () => confirms)
  return (
    <>
      <div className="fixed bottom-4 right-4 z-[100] flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2" aria-live="polite" role="status">
        {ts.map((t) => {
          const I = ICON[t.kind]
          return (
            <div key={t.id} className="kt-card flex items-start gap-2 p-3" style={{ boxShadow: 'var(--kt-shadow)' }}>
              <I size={18} className={`${TONE[t.kind]} mt-0.5 shrink-0`} aria-hidden />
              <div className="flex-1 text-sm">{t.text}</div>
              {t.action && (
                <button className="kt-btn sm" onClick={() => (t.action!.run(), dismissToast(t.id))}>
                  {t.action.label}
                </button>
              )}
              <button className="kt-btn ghost icon sm" aria-label="Dismiss" onClick={() => dismissToast(t.id)}>
                <X size={14} />
              </button>
            </div>
          )
        })}
      </div>
      {cs[0] && <ConfirmModal key={cs[0].id} c={cs[0]} />}
    </>
  )
}
