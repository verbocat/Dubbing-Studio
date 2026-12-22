import { useState, type CSSProperties } from 'react'
import { Globe } from 'lucide-react'
import { flagCountry, flagUrl } from '../lib/flags'

// The size is fixed right here (attributes and inline style), so a flag can never grow to fill its box.
const W = 20
const H = 15
const BOX: CSSProperties = { width: W, height: H, minWidth: W, flex: 'none', display: 'inline-block', verticalAlign: 'middle', borderRadius: 2 }

/** A small country flag for a language code. "auto" shows a small globe; an unknown code shows its letters. */
export default function LanguageFlag({ code }: { code: string }) {
  const [broken, setBroken] = useState(false)
  if (code === 'auto') return <Globe width={16} height={16} aria-hidden style={{ flex: 'none', width: 16, height: 16, color: 'var(--kt-muted)' }} />
  const cc = flagCountry(code)
  if (!cc || broken)
    return (
      <span
        aria-hidden
        style={{ ...BOX, background: 'var(--kt-s4)', color: 'var(--kt-muted)', fontSize: 8, lineHeight: `${H}px`, textAlign: 'center', fontWeight: 600, textTransform: 'uppercase' }}
      >
        {code.slice(0, 2)}
      </span>
    )
  return (
    <img
      src={flagUrl(cc)}
      width={W}
      height={H}
      alt=""
      aria-hidden
      draggable={false}
      onError={() => setBroken(true)}
      style={{ ...BOX, objectFit: 'cover', boxShadow: '0 0 0 1px rgba(0,0,0,0.25)' }}
    />
  )
}
