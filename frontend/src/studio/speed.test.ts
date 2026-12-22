import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: { get: async () => ({}) }, isAbort: () => false }))
vi.mock('../lib/audio', () => ({
  BufferCache: class {
    get() {
      return undefined
    }
    set() {}
    clear() {}
  },
  dbToGain: (db: number) => Math.pow(10, db / 20),
  getAudioContext: () => ({ currentTime: 0 }),
  resumeAudio: async () => ({}),
}))

import { Engine, SPEEDS } from './engine'

type Ctl = ConstructorParameters<typeof Engine>[0]

function setup(monitor: 'original' | 'dub' | 'mix' = 'original') {
  const s = { monitor, segments: [], tracks: [], project: { duration: 60 } }
  const ctl = { s, pid: 'p1', set: (x: object) => Object.assign(s, x), playhead: { set() {} } } as unknown as Ctl
  const e = new Engine(ctl)
  const video = document.createElement('video')
  Object.defineProperty(video, 'readyState', { value: 4 })
  video.src = 'http://x/v.mp4'
  e.attach(video)
  return { e, video, s }
}

describe('playback speed', () => {
  beforeEach(() => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
    vi.stubGlobal('requestAnimationFrame', () => 0)
  })

  it('offers exactly 1.0x, 1.25x, 1.5x and 2.0x', () => {
    expect([...SPEEDS]).toEqual([1, 1.25, 1.5, 2])
  })

  it('plays the video at the chosen speed with the pitch kept, and keeps it after pause', async () => {
    const { e, video } = setup()
    e.setSpeed(1.5)
    expect(video.defaultPlaybackRate).toBe(1.5)
    await e.play()
    expect(video.playbackRate).toBe(1.5)
    expect((video as HTMLVideoElement & { preservesPitch?: boolean }).preservesPitch).toBe(true)
    e.pause()
    await e.play()
    expect(video.playbackRate).toBe(1.5)
    e.setSpeed(2)
    expect(video.playbackRate).toBe(2)
    e.pause()
  })

  it('moves the final mix to the same speed, also when switching monitor mid-play', async () => {
    const { e, video } = setup('original')
    e.setUrls({ video: 'http://x/v.mp4', mix: 'http://x/mix.wav' })
    await e.play()
    e.setSpeed(1.25)
    e.setMonitor('mix')
    const mix = (e as unknown as { mixEl: HTMLAudioElement }).mixEl
    expect(mix.playbackRate).toBe(1.25)
    expect(video.playbackRate).toBe(1.25)
    expect(video.muted).toBe(true)
    e.setMonitor('original')
    expect(video.muted).toBe(false)
    expect(video.playbackRate).toBe(1.25)
    e.pause()
  })

  it('ignores a speed that is not offered', () => {
    const { e } = setup()
    e.setSpeed(3)
    expect(e.playbackSpeed).toBe(1)
  })
})
