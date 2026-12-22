import { useId, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import type { Language } from '../lib/types'
import { cls } from '../lib/format'
import LanguageFlag from './LanguageFlag'

/** Other names people type for a language (old names, the language's own name in Latin letters). */
const ALIASES: Record<string, string> = {
  fa: 'farsi', fil: 'tagalog pilipino', zh: 'mandarin putonghua', yue: 'chinese guangdong', ms: 'bahasa melayu', id: 'bahasa',
  no: 'bokmal norsk nynorsk', el: 'hellenic', ny: 'chewa nyanja', or: 'oriya', pa: 'panjabi', my: 'myanmar', km: 'cambodian',
  mni: 'meitei meetei', ckb: 'sorani', ku: 'kurmanji', ht: 'creole kreyol', bo: 'tibet', es: 'espanol castilian', de: 'deutsch',
  fr: 'francais', ja: 'nihongo', hi: 'hindustani', ur: 'hindustani', sw: 'kiswahili', nl: 'flemish', ca: 'valencian',
}

let natives: Map<string, string> | null = null
/** The language's name in its own language ('hi' -> 'हिन्दी'), from the browser; '' if the browser does not know it. */
export function nativeName(code: string): string {
  natives ??= new Map()
  if (!natives.has(code)) {
    let n: string
    try {
      n = new Intl.DisplayNames([code], { type: 'language' }).of(code) ?? ''
    } catch {
      n = '' // a code the browser does not know
    }
    natives.set(code, n && n.toLowerCase() !== code.toLowerCase() ? n : '')
  }
  return natives.get(code) ?? ''
}

const fold = (t: string) => t.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()

/** Best matches first: names that start with the typed text, then names, other names or codes that contain it. */
export function matchLanguages<T extends Language>(langs: T[], query: string): T[] {
  const q = fold(query.trim())
  if (!q) return langs
  const starts: T[] = []
  const contains: T[] = []
  for (const l of langs) {
    const n = fold(l.name)
    const c = l.code.toLowerCase()
    const words = n.split(/[\s()]+/)
    const other = `${ALIASES[c] ?? ''} ${fold(nativeName(l.code))}`
    if (n.startsWith(q) || c === q || words.some((w) => w.startsWith(q))) starts.push(l)
    else if (n.includes(q) || c.startsWith(q) || other.includes(q)) contains.push(l)
  }
  return [...starts, ...contains]
}

/**
 * A box you can type into: matching languages appear below it, and you pick one
 * with a click, or with the arrow keys and Enter. Esc closes the list.
 */
export default function LanguageSearch({
  languages,
  onPick,
  placeholder = 'Type a language',
  label,
  className,
}: {
  languages: Language[]
  onPick: (code: string) => void
  placeholder?: string
  label: string
  className?: string
}) {
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const listId = useId()
  const listRef = useRef<HTMLUListElement>(null)
  const hits = useMemo(() => matchLanguages(languages, q), [languages, q])
  const cur = Math.min(active, Math.max(0, hits.length - 1))

  const pick = (l: Language | undefined) => {
    if (!l) return
    onPick(l.code)
    setQ('')
    setActive(0)
    setOpen(false)
  }
  const move = (to: number) => {
    setOpen(true)
    setActive(to)
    listRef.current?.children[to]?.scrollIntoView?.({ block: 'nearest' }) // keep the highlighted language in view
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      if (hits.length) move(open ? Math.min(cur + 1, hits.length - 1) : cur)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      if (hits.length) move(Math.max(cur - 1, 0))
    } else if (e.key === 'Enter') {
      // never submit the surrounding form from this box
      e.preventDefault()
      if (open) pick(hits[cur])
    } else if (e.key === 'Escape') {
      if (open) {
        e.preventDefault()
        e.stopPropagation()
        setOpen(false)
      }
    }
  }

  return (
    <div className={cls('relative', className)}>
      <input
        type="text"
        role="combobox"
        aria-label={label}
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && hits.length ? `${listId}-${cur}` : undefined}
        autoComplete="off"
        spellCheck={false}
        className="kt-input"
        placeholder={placeholder}
        value={q}
        onChange={(e) => {
          setQ(e.target.value)
          setActive(0)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onClick={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={onKey}
      />
      {open && (
        <ul
          id={listId}
          ref={listRef}
          role="listbox"
          aria-label={label}
          className="kt-card absolute left-0 right-0 z-30 m-0 mt-1 max-h-60 list-none overflow-auto p-1"
          style={{ boxShadow: 'var(--kt-shadow)' }}
        >
          {hits.length === 0 && <li className="px-2 py-1 text-sm text-muted">No language matches "{q.trim()}"</li>}
          {hits.map((l, i) => (
            <li
              key={l.code}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === cur}
              className={cls('flex cursor-pointer items-center gap-2 rounded-r2 px-2 py-1 text-sm', i === cur && 'bg-s3')}
              // mousedown, not click: picks before the box loses focus and closes the list
              onMouseDown={(e) => {
                e.preventDefault()
                pick(l)
              }}
              onMouseEnter={() => setActive(i)}
            >
              <LanguageFlag code={l.code} />
              <span>
                {l.name} <span className="text-faint">{l.code}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
