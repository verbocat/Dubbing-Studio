import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'

const login = vi.fn(async () => {})
vi.mock('../state/auth', () => ({ useAuth: () => ({ user: null, login }) }))
vi.mock('../components/Shell', () => ({ ThemeToggle: () => null }))

import Login from './Login'

afterEach(cleanup)

describe('login page', () => {
  it('opens with empty, locked boxes so the browser cannot fill them on load', () => {
    render(<MemoryRouter><Login /></MemoryRouter>)
    const email = screen.getByLabelText('Email') as HTMLInputElement
    const pw = screen.getByLabelText('Password') as HTMLInputElement
    expect(email.value).toBe('')
    expect(pw.value).toBe('')
    expect(email.readOnly && pw.readOnly).toBe(true)
    expect(email.autocomplete).toBe('username')
    expect(pw.autocomplete).toBe('current-password')
  })

  it('a click into the email box unlocks both boxes, and signing in still works', async () => {
    render(<MemoryRouter><Login /></MemoryRouter>)
    const email = screen.getByLabelText('Email') as HTMLInputElement
    const pw = screen.getByLabelText('Password') as HTMLInputElement
    await userEvent.click(email)
    expect(email.readOnly || pw.readOnly).toBe(false)
    await userEvent.type(email, 'me@example.com')
    await userEvent.type(pw, 'Secret123')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(login).toHaveBeenCalledWith('me@example.com', 'Secret123')
  })

  it('Tab from the keyboard unlocks the boxes too', async () => {
    render(<MemoryRouter><Login /></MemoryRouter>)
    await userEvent.tab()
    await userEvent.tab()
    expect((screen.getByLabelText('Email') as HTMLInputElement).readOnly).toBe(false)
  })
})
