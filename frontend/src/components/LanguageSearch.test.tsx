import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import LanguageSearch, { matchLanguages } from './LanguageSearch'
import { speakerVoiceLabel } from '../studio/tabs/SegmentTab'
import type { Language, Speaker, Voice } from '../lib/types'

const LANGS: Language[] = [
  { code: 'en', name: 'English' },
  { code: 'hi', name: 'Hindi' },
  { code: 'de', name: 'German' },
  { code: 'ta', name: 'Tamil' },
  { code: 'ml', name: 'Malayalam' },
]

afterEach(cleanup)

describe('language search', () => {
  it('puts names that start with the text first, then names that contain it', () => {
    expect(matchLanguages(LANGS, 'ma').map((l) => l.code)).toEqual(['ml', 'de'])
    expect(matchLanguages(LANGS, '  ').length).toBe(5)
    expect(matchLanguages(LANGS, 'hi').map((l) => l.code)).toEqual(['hi'])
    expect(matchLanguages(LANGS, 'zz')).toEqual([])
  })

  it('typing shows matches and a click picks one', async () => {
    const onPick = vi.fn()
    render(<LanguageSearch label="Add a subtitle language" languages={LANGS} onPick={onPick} />)
    const box = screen.getByRole('combobox', { name: 'Add a subtitle language' })
    await userEvent.type(box, 'ger')
    const opts = screen.getAllByRole('option')
    expect(opts).toHaveLength(1)
    await userEvent.click(opts[0])
    expect(onPick).toHaveBeenCalledWith('de')
    expect(box).toHaveValue('')
  })

  it('arrow keys and Enter pick, and Enter never submits the form', async () => {
    const onPick = vi.fn()
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault())
    render(
      <form onSubmit={onSubmit}>
        <LanguageSearch label="Add a subtitle language" languages={LANGS} onPick={onPick} />
      </form>,
    )
    const box = screen.getByRole('combobox')
    await userEvent.type(box, 'a')
    await userEvent.keyboard('{ArrowDown}{Enter}')
    expect(onPick).toHaveBeenCalledTimes(1)
    expect(onSubmit).not.toHaveBeenCalled()
    await userEvent.type(box, 'xyz')
    expect(screen.getByText(/No language matches/)).toBeInTheDocument()
    await userEvent.keyboard('{Enter}')
    expect(onPick).toHaveBeenCalledTimes(1)
    expect(onSubmit).not.toHaveBeenCalled()
  })
})

describe('voice for this line', () => {
  const sp = (over: Partial<Speaker>): Speaker =>
    ({ id: 's1', label: 'A', name: 'Teacher', gender: '', age: '', notes: '', color: '', voice_id: null, voice: null, voice_locked: false, settings: {}, consent: null, ...over }) as Speaker
  it('names the voice the speaker really uses', () => {
    expect(speakerVoiceLabel(sp({ voice_id: 'v1', voice: { id: 'v1', name: 'Aria', provider: 'el', source: 'library' } }), [])).toBe("Aria (Teacher's voice)")
    expect(speakerVoiceLabel(sp({ voice_id: 'v2' }), [{ id: 'v2', name: 'Raj' } as Voice])).toBe("Raj (Teacher's voice)")
    expect(speakerVoiceLabel(sp({}), [])).toBe("Teacher's voice (no voice chosen yet)")
    expect(speakerVoiceLabel(undefined, [])).toMatch(/no speaker/)
  })
})
