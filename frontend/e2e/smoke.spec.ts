import { test, expect } from '@playwright/test'

const EMAIL = process.env.E2E_EMAIL ?? 'admin@test.dev'
const PASSWORD = process.env.E2E_PASSWORD ?? ''

test('sign in and reach the dashboard', async ({ page, request }) => {
  const up = await request.get('/api/dub/v2/auth/me').catch(() => null)
  test.skip(!up || !PASSWORD, 'Needs the dev servers and E2E_PASSWORD')
  await page.goto('/login')
  await page.getByLabel('Email').fill(EMAIL)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { name: 'Projects' })).toBeVisible()
  await page.keyboard.press('Control+k')
  await expect(page.getByRole('dialog', { name: /command palette/i })).toBeVisible()
})
