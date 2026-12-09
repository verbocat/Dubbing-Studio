/** Tiny IndexedDB buffer for edits that could not reach the server yet. */
export interface PendingEdit {
  key: string
  projectId: string
  segId: string
  fields: Record<string, unknown>
  ts: number
}

const DB = 'noun-studio'
const STORE = 'pending'

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') return reject(new Error('no indexedDB'))
    const r = indexedDB.open(DB, 1)
    r.onupgradeneeded = () => r.result.createObjectStore(STORE, { keyPath: 'key' })
    r.onsuccess = () => resolve(r.result)
    r.onerror = () => reject(r.error)
  })
}

async function tx<T>(mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await open()
  try {
    return await new Promise<T>((resolve, reject) => {
      const t = db.transaction(STORE, mode)
      const req = fn(t.objectStore(STORE))
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => reject(req.error)
    })
  } finally {
    db.close()
  }
}

export const pendingKey = (projectId: string, segId: string) => `${projectId}:${segId}`

export async function putPending(e: Omit<PendingEdit, 'key'>): Promise<void> {
  try {
    await tx('readwrite', (s) => s.put({ ...e, key: pendingKey(e.projectId, e.segId) }))
  } catch {
    /* storage unavailable: edits stay in memory only */
  }
}
export async function deletePending(projectId: string, segId: string): Promise<void> {
  try {
    await tx('readwrite', (s) => s.delete(pendingKey(projectId, segId)))
  } catch {
    /* ignore */
  }
}
export async function listPending(projectId: string): Promise<PendingEdit[]> {
  try {
    const all = (await tx('readonly', (s) => s.getAll())) as PendingEdit[]
    return all.filter((p) => p.projectId === projectId)
  } catch {
    return []
  }
}
