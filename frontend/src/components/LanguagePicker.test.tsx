import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import LanguagePicker from './LanguagePicker'
import { matchLanguages } from './LanguageSearch'
import { FLAG_FILES, LANG_FLAG, flagCountry } from '../lib/flags'
import { serviceLabel } from '../lib/brand'
import type { Language } from '../lib/types'

// files read at build time by the test runner (no Node file APIs needed)
const FLAG_SVGS = import.meta.glob('../../public/flags/*.svg', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const SOURCES = import.meta.glob(['../**/*.ts', '../**/*.tsx', '!../**/*.test.ts', '!../**/*.test.tsx', '!../lib/brand.ts'], {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

const LANGS: Language[] = [
  { code: 'en', name: 'English' },
  { code: 'hi', name: 'Hindi' },
  { code: 'zh', name: 'Chinese (Mandarin)' },
  { code: 'de', name: 'German' },
  { code: 'fa', name: 'Persian' },
  { code: 'sq', name: 'Albanian', voice: false, transcribe: false },
]

afterEach(cleanup)

function setup(props: Partial<Parameters<typeof LanguagePicker>[0]> = {}) {
  const onChange = vi.fn()
  render(<LanguagePicker id="dub" label="Dub language" languages={LANGS} value="hi" onChange={onChange} {...props} />)
  return { onChange, button: screen.getByRole('combobox', { name: /Dub language/ }) }
}

describe('language picker', () => {
  it('looks like the old dropdown: the chosen language with one small flag', () => {
    const { button } = setup()
    expect(button).toHaveTextContent('Hindi')
    const img = button.querySelector('img')!
    expect(img.getAttribute('src')).toMatch(/flags\/in\.svg$/)
    // the size is fixed on the picture itself, so it can never fill the field
    expect(img.getAttribute('width')).toBe('20')
    expect(img.getAttribute('height')).toBe('15')
    expect(img.style.width).toBe('20px')
    expect(img.style.height).toBe('15px')
  })

  it('opens a plain list in the old order, a small flag on every row, no search box', async () => {
    const { button } = setup()
    await userEvent.click(button)
    const rows = screen.getAllByRole('option')
    expect(rows.map((o) => o.querySelector('span')?.textContent)).toEqual(LANGS.map((l) => l.name))
    expect(rows.every((o) => o.querySelector('img')?.getAttribute('width') === '20')).toBe(true)
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(rows[1]).toHaveAttribute('aria-selected', 'true')
  })

  it('arrows and Enter pick; the list closes and focus stays on the field', async () => {
    const { onChange, button } = setup()
    await userEvent.click(button)
    await userEvent.keyboard('{ArrowDown}{Enter}') // from Hindi to the next row
    expect(onChange).toHaveBeenCalledWith('zh')
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(button).toHaveFocus()
  })

  it('typing a letter jumps to a language, like a plain select', async () => {
    const { onChange, button } = setup()
    button.focus()
    await userEvent.keyboard('g')
    await userEvent.keyboard('{Enter}')
    expect(onChange).toHaveBeenCalledWith('de')
  })

  it('a language that cannot be the dub is greyed out with the reason and cannot be picked', async () => {
    const { onChange, button } = setup({ blocked: (l) => (l.voice === false ? 'Subtitles only' : null) })
    await userEvent.click(button)
    const alb = screen.getByRole('option', { name: /Albanian/ })
    expect(alb).toHaveAttribute('aria-disabled', 'true')
    expect(alb).toHaveTextContent('Subtitles only')
    await userEvent.click(alb)
    expect(onChange).not.toHaveBeenCalled()
    await userEvent.keyboard('{End}{Enter}') // End skips the greyed-out last row
    expect(onChange).toHaveBeenCalledWith('fa')
  })

  it('Esc closes without picking and never submits a form', async () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault())
    const onChange = vi.fn()
    render(
      <form onSubmit={onSubmit}>
        <LanguagePicker label="Source language" languages={LANGS} value="en" onChange={onChange} withAuto />
      </form>,
    )
    await userEvent.click(screen.getByRole('combobox', { name: /Source language/ }))
    expect(screen.getAllByRole('option')[0]).toHaveTextContent('Detect automatically')
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(onChange).not.toHaveBeenCalled()
    expect(onSubmit).not.toHaveBeenCalled()
  })
})

describe('flags', () => {
  it('every language Dubbing Studio offers has a bundled flag picture', () => {
    const files = new Set(Object.keys(FLAG_SVGS).map((f) => f.split('/').pop()!.replace(/\.svg$/, '')))
    for (const cc of FLAG_FILES) expect(files.has(cc), cc).toBe(true)
    expect(Object.keys(LANG_FLAG).length).toBeGreaterThanOrEqual(114)
    expect(FLAG_SVGS['../../public/flags/cn.svg']).toContain('<svg')
  })

  it('maps languages and regional codes to countries', () => {
    expect(flagCountry('zh')).toBe('cn')
    expect(flagCountry('hi')).toBe('in')
    expect(flagCountry('pt-BR')).toBe('br')
    expect(flagCountry('es_419')).toBe('es')
    expect(flagCountry('auto')).toBe('')
    expect(flagCountry('xx')).toBe('')
  })

  it('search ignores accents and finds a language by its own name', () => {
    expect(matchLanguages(LANGS, 'hindi').map((l) => l.code)).toEqual(['hi'])
    expect(matchLanguages(LANGS, 'deutsch').map((l) => l.code)).toEqual(['de'])
    expect(matchLanguages(LANGS, 'mandarin').map((l) => l.code)).toEqual(['zh'])
  })
})

describe('no outside service names on screen', () => {
  it('turns connector ids into Dubbing Studio names', () => {
    expect(serviceLabel('elevenlabs_tts')).toBe('Studio voice engine')
    expect(serviceLabel('tts:elevenlabs_tts')).toBe('Studio voice engine')
    expect(serviceLabel('gemini')).toBe('Studio AI helper')
    expect(serviceLabel('local_demucs')).toBe('Studio voice separation')
    expect(serviceLabel('centroid')).toBe('Centroid translation')
    expect(serviceLabel('google_something_new')).toBe('Studio service')
    expect(serviceLabel('')).toBe('')
  })

  it('no screen text in the app names an outside service', () => {
    const bad: string[] = []
    expect(Object.keys(SOURCES).length).toBeGreaterThan(30)
    for (const [file, text] of Object.entries(SOURCES)) {
      text.split('\n').forEach((line, i) => {
        const t = line.trim()
        if (t.startsWith('//') || t.startsWith('*') || t.startsWith('/*')) return // comments are not on screen
        if (/ElevenLabs|Eleven Labs|Gemini|Demucs|Scribe|Google|OpenAI/.test(t.replace(/\/\/.*$|\/\*.*?\*\//g, ''))) bad.push(`${file}:${i + 1}`)
      })
    }
    expect(bad).toEqual([])
  })
})
