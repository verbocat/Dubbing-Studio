import { API_BASE, ApiError, api, getCsrf } from './api'

export interface UploadHandle {
  projectId: string
  assetId?: string
  chunkSize?: number
}
export interface UploadProgress {
  received: number
  size: number
}

function putChunk(url: string, blob: Blob, offset: number, signal: AbortSignal, onBytes: (n: number) => void): Promise<{ received: number }> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest()
    x.open('PUT', url)
    x.withCredentials = true
    x.setRequestHeader('Upload-Offset', String(offset))
    const t = getCsrf()
    if (t) x.setRequestHeader('X-CSRF-Token', t)
    x.upload.onprogress = (e) => e.lengthComputable && onBytes(e.loaded)
    x.onload = () => {
      let body: any = {}
      try {
        body = JSON.parse(x.responseText)
      } catch {
        /* non-JSON */
      }
      if (x.status >= 200 && x.status < 300) resolve(body)
      else reject(new ApiError(x.status, body.detail ?? 'The upload was interrupted. You can resume it.', body.code ?? 'upload'))
    }
    x.onerror = () => reject(new ApiError(0, 'The connection dropped. You can resume the upload where it stopped.', 'network'))
    x.onabort = () => reject(new DOMException('Aborted', 'AbortError'))
    signal.addEventListener('abort', () => x.abort(), { once: true })
    x.send(blob)
  })
}

/**
 * Resumable chunked upload. Pass the same handle again after a failure or cancel to continue
 * from the byte count the server confirms. Returns the asset id once every byte is stored.
 */
export async function uploadFile(file: File, h: UploadHandle, onProgress: (p: UploadProgress) => void, signal: AbortSignal): Promise<UploadHandle> {
  if (!h.assetId) {
    const init = await api.post<{ asset_id: string; chunk_size: number }>(`/projects/${h.projectId}/upload`, { name: file.name, size: file.size }, { signal })
    h.assetId = init.asset_id
    h.chunkSize = init.chunk_size
  }
  const base = `${API_BASE}/projects/${h.projectId}/upload/${h.assetId}`
  const chunk = h.chunkSize ?? 8 * 1024 * 1024
  let st = await api.get<{ received: number; size: number }>(`/projects/${h.projectId}/upload/${h.assetId}`, { signal })
  let received = st.received
  onProgress({ received, size: file.size })
  while (received < file.size) {
    const end = Math.min(file.size, received + chunk)
    try {
      const r = await putChunk(base, file.slice(received, end), received, signal, (n) => onProgress({ received: received + n, size: file.size }))
      received = r.received ?? end
    } catch (e) {
      if (e instanceof ApiError && e.code === 'offset_mismatch') {
        st = await api.get(`/projects/${h.projectId}/upload/${h.assetId}`, { signal })
        received = st.received
        continue
      }
      throw e
    }
    onProgress({ received, size: file.size })
  }
  return h
}
