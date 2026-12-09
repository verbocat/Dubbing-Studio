/** Thin fetch wrapper: cookie session, CSRF header, plain-sentence errors, abort support. */
export const API_BASE = '/api/dub/v2'

export class ApiError extends Error {
  status: number
  code: string
  detail: string
  constructor(status: number, detail: string, code: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.code = code
  }
}

let csrf = ''
export const setCsrf = (t: string) => {
  csrf = t
}
export const getCsrf = () => csrf

type ErrorListener = (e: ApiError, opts: RequestOpts) => void
let errorListener: ErrorListener | null = null
let unauthorizedListener: (() => void) | null = null
export const onApiError = (fn: ErrorListener | null) => {
  errorListener = fn
}
export const onUnauthorized = (fn: (() => void) | null) => {
  unauthorizedListener = fn
}

export interface RequestOpts {
  signal?: AbortSignal
  params?: Record<string, string | number | boolean | undefined | null>
  /** do not show an error toast (the caller handles the error itself) */
  quiet?: boolean
  headers?: Record<string, string>
}

export function qs(params?: RequestOpts['params']): string {
  if (!params) return ''
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '' || v === false) continue
    u.set(k, String(v))
  }
  const s = u.toString()
  return s ? `?${s}` : ''
}

function plainError(status: number, body: unknown): ApiError {
  const b = (body ?? {}) as { detail?: unknown; code?: string }
  let detail = typeof b.detail === 'string' ? b.detail : ''
  if (!detail && Array.isArray(b.detail)) detail = 'Some of the values you entered are not valid.'
  if (!detail) {
    detail =
      status === 0
        ? 'Could not reach the server. Check your connection and try again.'
        : status >= 500
          ? 'Something went wrong on the server. Please try again in a moment.'
          : 'That did not work. Please try again.'
  }
  return new ApiError(status, detail, b.code ?? (status === 0 ? 'network' : 'error'))
}

export async function request<T = unknown>(method: string, path: string, body?: unknown, opts: RequestOpts = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...opts.headers }
  let payload: BodyInit | undefined
  if (body instanceof FormData || body instanceof Blob || body instanceof ArrayBuffer) {
    payload = body as BodyInit
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }
  if (method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}${qs(opts.params)}`, {
      method,
      headers,
      body: payload,
      credentials: 'same-origin',
      signal: opts.signal,
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    const err = plainError(0, null)
    if (!opts.quiet) errorListener?.(err, opts)
    throw err
  }
  let data: unknown = null
  const text = await res.text()
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }
  if (!res.ok) {
    const err = plainError(res.status, data)
    if (res.status === 401 && !path.startsWith('/auth/')) unauthorizedListener?.()
    if (!opts.quiet && res.status !== 401) errorListener?.(err, opts)
    throw err
  }
  return data as T
}

export const api = {
  get: <T = unknown>(path: string, opts?: RequestOpts) => request<T>('GET', path, undefined, opts),
  post: <T = unknown>(path: string, body?: unknown, opts?: RequestOpts) => request<T>('POST', path, body ?? {}, opts),
  put: <T = unknown>(path: string, body?: unknown, opts?: RequestOpts) => request<T>('PUT', path, body ?? {}, opts),
  patch: <T = unknown>(path: string, body?: unknown, opts?: RequestOpts) => request<T>('PATCH', path, body ?? {}, opts),
  del: <T = unknown>(path: string, opts?: RequestOpts) => request<T>('DELETE', path, undefined, opts),
}

export const isAbort = (e: unknown) => (e as Error)?.name === 'AbortError'
