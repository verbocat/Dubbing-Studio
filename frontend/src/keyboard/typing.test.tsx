import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ShortcutHost, useShortcutHandlers } from './dispatcher'
import { resetAll, setSingleKeys } from './keymap'

const fired: string[] = []
const IDS = ['transport.play_pause', 'edit.split', 'transport.step_back', 'view.monitor_dub', 'dub.save_regen', 'dub.approve_next', 'app.escape', 'edit.undo']

function Harness({ children }: { children: React.ReactNode }) {
  useShortcutHandlers(Object.fromEntries(IDS.map((id) => [id, () => void fired.push(id)])), 'editor')
  return <div>{children}</div>
}
function App({ children }: { children: React.ReactNode }) {
  return (
    <>
      <ShortcutHost />
      <Harness>{children}</Harness>
    </>
  )
}

beforeEach(() => {
  fired.length = 0
  resetAll()
  setSingleKeys(true)
})
afterEach(cleanup)

describe('typing safety', () => {
  it('fires single-key shortcuts when no field is focused', async () => {
    const u = userEvent.setup()
    render(<App><span>x</span></App>)
    await u.keyboard('s')
    await u.keyboard('2')
    expect(fired).toContain('edit.split')
    expect(fired).toContain('view.monitor_dub')
  })

  it.each([
    ['input', <input aria-label="field" key="i" />],
    ['textarea', <textarea aria-label="field" key="t" />],
  ])('never fires letters, digits, space or arrows in a %s', async (_n, el) => {
    const u = userEvent.setup()
    render(<App>{el}</App>)
    screen.getByLabelText('field').focus()
    await u.keyboard('s 2 jkl{ArrowLeft}{ArrowRight}{Delete}{Backspace}')
    expect(fired).toEqual([])
  })

  it('does not change the text typed into the field', async () => {
    const u = userEvent.setup()
    render(<App><input aria-label="field" /></App>)
    await u.type(screen.getByLabelText('field'), 'split 2 now')
    expect(screen.getByLabelText('field')).toHaveValue('split 2 now')
    expect(fired).toEqual([])
  })

  it('does not fire native undo while typing', async () => {
    const u = userEvent.setup()
    render(<App><input aria-label="field" /></App>)
    screen.getByLabelText('field').focus()
    await u.keyboard('{Control>}z{/Control}')
    expect(fired).toEqual([])
  })

  it('still allows Ctrl+Enter and Esc inside a text field', async () => {
    const u = userEvent.setup()
    render(<App><textarea aria-label="field" /></App>)
    screen.getByLabelText('field').focus()
    await u.keyboard('{Control>}{Enter}{/Control}')
    await u.keyboard('{Escape}')
    expect(fired).toEqual(['dub.save_regen', 'app.escape'])
  })

  it('keeps Space and Enter for a focused button', async () => {
    const u = userEvent.setup()
    const click = vi.fn()
    render(<App><button onClick={click}>go</button></App>)
    screen.getByText('go').focus()
    await u.keyboard(' ')
    await u.keyboard('{Enter}')
    expect(click).toHaveBeenCalledTimes(2)
    expect(fired).toEqual([])
  })

  it('ignores single keys when the setting is off but keeps modified ones', async () => {
    const u = userEvent.setup()
    setSingleKeys(false)
    render(<App><span>x</span></App>)
    await u.keyboard('s')
    await u.keyboard('{Control>}{Enter}{/Control}')
    expect(fired).toEqual(['dub.save_regen'])
  })
})
