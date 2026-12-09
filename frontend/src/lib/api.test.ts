import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, onApiError, onUnauthorized, qs, setCsrf } from './api'

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

let fetchMock: ReturnType<typeof vi.fn>
beforeEach(() => {
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  setCsrf('')
  onApiError(null)
  onUnauthorized(null)
})
afterEach(() => vi.unstubAllGlobals())

const hdr = (call: number, name: string) => {
  const h = fetchMock.mock.calls[call][1].headers as Record<string, string> | Headers
  return h instanceof Headers ? h.get(name) : (h[name] ?? undefined)
}

describe('api client', () => {
  it('uses the versioned base path and drops empty params', async () => {
    fetchMock.mockResolvedValue(json(200, { ok: true }))
    await api.get('/projects', { params: { page: 2, q: '' } })
    expect(fetchMock.mock.calls[0][0]).toBe('/api/dub/v2/projects?page=2')
  })

  it('sends the CSRF token on non-GET requests only', async () => {
    setCsrf('tok123')
    fetchMock.mockImplementation(async () => json(200, {}))
    await api.get('/x')
    await api.post('/x', { a: 1 })
    await api.patch('/x', { a: 1 })
    await api.del('/x')
    expect(fetchMock.mock.calls.map((c) => c[1].method)).toEqual(['GET', 'POST', 'PATCH', 'DELETE'])
    expect(hdr(0, 'X-CSRF-Token') ?? null).toBeNull()
    expect(hdr(1, 'X-CSRF-Token')).toBe('tok123')
    expect(hdr(3, 'X-CSRF-Token')).toBe('tok123')
  })

  it('turns {detail, code} errors into ApiError and notifies once', async () => {
    const seen: string[] = []
    onApiError((e) => seen.push(e.detail))
    fetchMock.mockResolvedValue(json(409, { detail: 'Someone changed this line.', code: 'revision_conflict' }))
    const err = await api.patch('/segments/1', {}).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err).toMatchObject({ status: 409, code: 'revision_conflict', detail: 'Someone changed this line.' })
    expect(seen).toEqual(['Someone changed this line.'])
  })

  it('stays quiet when asked, and still rejects', async () => {
    const seen: string[] = []
    onApiError((e) => seen.push(e.detail))
    fetchMock.mockResolvedValue(json(404, { detail: 'Not found.', code: 'not_found' }))
    await expect(api.get('/x', { quiet: true })).rejects.toMatchObject({ code: 'not_found' })
    expect(seen).toEqual([])
  })

  it('writes a plain sentence for network failures', async () => {
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const e = (await api.get('/x', { quiet: true }).catch((x) => x)) as ApiError
    expect(e).toBeInstanceOf(ApiError)
    expect(e.detail).not.toMatch(/Failed to fetch|TypeError/)
  })

  it('signals a lost session on 401', async () => {
    const out = vi.fn()
    onUnauthorized(out)
    fetchMock.mockResolvedValue(json(401, { detail: 'Please sign in.', code: 'unauthorized' }))
    await expect(api.get('/projects', { quiet: true })).rejects.toBeInstanceOf(ApiError)
    expect(out).toHaveBeenCalled()
  })

  it('passes aborts through untouched', async () => {
    const ac = new AbortController()
    fetchMock.mockImplementation(
      (_u: string, init: RequestInit) => new Promise((_, rej) => init.signal!.addEventListener('abort', () => rej(new DOMException('Aborted', 'AbortError')))),
    )
    const p = api.get('/slow', { signal: ac.signal })
    ac.abort()
    await expect(p).rejects.toMatchObject({ name: 'AbortError' })
  })

  it('builds query strings without empty values', () => {
    expect(qs({ a: 1, b: '', c: undefined, f: 'x y' })).toBe('?a=1&f=x+y')
    expect(qs({})).toBe('')
  })
})
