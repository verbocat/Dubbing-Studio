import { describe, expect, it } from 'vitest'
import { barMs } from './lineStatus'
import type { Segment } from '../lib/types'

const seg = (fit: Partial<Segment['fit']>, stale = false) =>
  ({ audio_stale: stale, fit: { band: 'green', est_ms: 3000, slot_ms: 4000, measured_ms: 3500, rate: 1, tempo: 1, overrun_ms: 0, extend_ms: 0, ...fit } }) as unknown as Segment

describe('fit bar length', () => {
  it('draws the length the server pinned, whatever the audio state', () => {
    expect(barMs(seg({ shown_ms: 3200 }))).toBe(3200)
    expect(barMs(seg({ shown_ms: 3200 }, true))).toBe(3200) // Regenerate marks the audio stale: the bar must not jump to the estimate
  })
  it('falls back to real length, then estimate, for an older server', () => {
    expect(barMs(seg({}))).toBe(3500)
    expect(barMs(seg({}, true))).toBe(3000)
  })
})
