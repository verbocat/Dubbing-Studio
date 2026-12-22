import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { ChevronDown } from 'lucide-react'
import type { Language } from '../lib/types'
import LanguageFlag from './LanguageFlag'

export const AUTO_LANGUAGE: Language = { code: 'auto', name: 'Detect automatically' }

/**
 * The language dropdown: looks and works like a plain select, with a small country flag left of every language
 * (a plain select cannot show pictures). Click to open; arrows move, typing a letter jumps to a language,
 * Enter picks, Esc closes. A language that cannot be chosen here stays in the list, greyed out with the reason.
 * Styles are plain CSS in index.css (.kt-lang-*).
 */
export default function LanguagePicker({
  id,
  label,
  languages,
  value,
  onChange,
  blocked,
  withAuto = false,
}: {
  id?: string
  label: string
  languages: Language[]
  value: string
  onChange: (code: string) => void
  blocked?: (l: Language) => string | null | undefined
  withAuto?: boolean
}) {
  const opts = withAuto ? [AUTO_LANGUAGE, ...languages] : languages // same order as before: English, Hindi, then A to Z
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const root = useRef<HTMLDivElement>(null)
  const btn = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const typed = useRef({ text: '', at: 0 })
  const current = opts.find((l) => l.code === value) ?? { code: value, name: value }
  const listId = `${id ?? 'lang'}-list`

  const why = (l: Language) => (l.code === 'auto' ? null : (blocked?.(l) ?? null))
  const usable = (i: number) => i >= 0 && i < opts.length && !why(opts[i])
  const step = (from: number, dir: 1 | -1) => {
    for (let i = from + dir; i >= 0 && i < opts.length; i += dir) if (usable(i)) return i
    return from
  }
  const show = () => {
    const sel = opts.findIndex((l) => l.code === value)
    setActive(sel >= 0 ? sel : 0)
    setOpen(true)
  }
  const close = () => {
    setOpen(false)
    btn.current?.focus()
  }
  const pick = (l: Language | undefined) => {
    if (!l || why(l)) return
    onChange(l.code)
    close()
  }
  // typing letters jumps to the first language that starts with them, like a plain select
  const jump = (ch: string) => {
    const now = Date.now()
    const t = typed.current
    t.text = now - t.at < 800 ? t.text + ch.toLowerCase() : ch.toLowerCase()
    t.at = now
    const i = opts.findIndex((l, n) => usable(n) && l.code !== 'auto' && l.name.toLowerCase().startsWith(t.text))
    if (i >= 0) {
      setActive(i)
      if (!open) setOpen(true)
    }
  }

  useEffect(() => {
    if (open) list.current?.querySelector(`[data-i="${active}"]`)?.scrollIntoView?.({ block: 'nearest' })
  }, [open, active])
  useEffect(() => {
    if (!open) return
    const h = (e: MouseEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [open])

  const onKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (!open) {
      if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) {
        e.preventDefault()
        show()
      } else if (e.key.length === 1 && /\S/.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault()
        jump(e.key)
      }
      return
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActive((a) => step(a, 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActive((a) => step(a, -1))
    } else if (e.key === 'Home') {
      e.preventDefault()
      setActive(step(-1, 1))
    } else if (e.key === 'End') {
      e.preventDefault()
      setActive(step(opts.length, -1))
    } else if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault() // never submits the surrounding form
      pick(opts[active])
    } else if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation() // a dialog around it stays open
      close()
    } else if (e.key === 'Tab') {
      setOpen(false)
    } else if (e.key.length === 1 && /\S/.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault()
      jump(e.key)
    }
  }

  return (
    <div ref={root} className="kt-lang">
      <button
        ref={btn}
        id={id}
        type="button"
        className="kt-select kt-lang-btn"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={listId}
        aria-activedescendant={open ? `${listId}-${active}` : undefined}
        aria-label={`${label}: ${current.name}`}
        onClick={() => (open ? setOpen(false) : show())}
        onKeyDown={onKey}
      >
        <LanguageFlag code={current.code} />
        <span className="kt-lang-name">{current.name}</span>
        <ChevronDown width={14} height={14} aria-hidden style={{ flex: 'none', color: 'var(--kt-muted)' }} />
      </button>
      {open && (
        <ul id={listId} ref={list} role="listbox" aria-label={label} className="kt-lang-list">
          {opts.map((l, i) => {
            const reason = why(l)
            return (
              <li
                key={l.code}
                id={`${listId}-${i}`}
                data-i={i}
                role="option"
                aria-selected={l.code === value}
                aria-disabled={reason ? true : undefined}
                title={reason ?? undefined}
                className={`kt-lang-opt${i === active && !reason ? ' active' : ''}`}
                // mousedown, not click: the button keeps focus
                onMouseDown={(e) => {
                  e.preventDefault()
                  pick(l)
                }}
                onMouseMove={() => usable(i) && setActive(i)}
              >
                <LanguageFlag code={l.code} />
                <span className="kt-lang-name">{l.name}</span>
                {reason && <span className="kt-lang-tag">{reason}</span>}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
