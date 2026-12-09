/** One AudioContext for the whole app: browsers cap how many may exist. */
let ctx: AudioContext | null = null

export function getAudioContext(): AudioContext {
  if (!ctx) {
    const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
    ctx = new AC({ latencyHint: 'interactive' })
  }
  return ctx
}

export async function resumeAudio() {
  const c = getAudioContext()
  if (c.state === 'suspended') await c.resume().catch(() => {})
  return c
}

export const dbToGain = (db: number) => Math.pow(10, db / 20)

/** Small LRU of decoded clips so only a window around the playhead stays in memory. */
export class BufferCache {
  private m = new Map<string, AudioBuffer>()
  constructor(private max = 40) {}
  get(k: string) {
    const v = this.m.get(k)
    if (v) {
      this.m.delete(k)
      this.m.set(k, v)
    }
    return v
  }
  set(k: string, v: AudioBuffer) {
    this.m.set(k, v)
    while (this.m.size > this.max) this.m.delete(this.m.keys().next().value as string)
  }
  clear() {
    this.m.clear()
  }
}
