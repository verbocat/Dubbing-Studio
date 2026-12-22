import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Segment } from '../lib/types'

const calls: { method: string; path: string; body?: any }[] = []
let server: Map<string, Segment>

vi.mock('../lib/api', () => {
  class ApiError extends Error {
    status = 400
    code = ''
    detail = ''
  }
  const patch = async (path: string, body: any) => {
    calls.push({ method: 'PATCH', path, body })
    const id = path.split('/').pop()!
    const s = { ...server.get(id)! }
    const audioKeys = ['translation', 'voice_override_id', 'speed', 'delivery', 'start', 'end', 'kind', 'speaker_id']
    for (const [k, v] of Object.entries(body)) if (!['revision', 'regenerate', 'force'].includes(k)) (s as any)[k] = v
    if (Object.keys(body).some((k) => audioKeys.includes(k))) s.audio_stale = true
    s.revision += 1
    server.set(id, s)
    return s
  }
  const post = async (path: string, body: any) => {
    calls.push({ method: 'POST', path, body })
    const m = path.match(/segments\/([^/]+)\/takes\/([^/]+)\/activate$/)
    if (m) {
      const s = { ...server.get(m[1])!, active_audio_id: m[2], audio_stale: !!body?.stale, has_audio: true }
      s.revision += 1
      server.set(m[1], s)
      return s
    }
    if (path.endsWith('/regenerate')) return { job_id: 'j1' }
    if (path.endsWith('/remix')) return { job_id: 'j2' }
    return {}
  }
  return {
    ApiError,
    isAbort: () => false,
    api: { patch, post, get: async () => ({ items: [], total: 0 }), del: async () => ({}) },
  }
})

const confirmMock = vi.fn(async (_o: { title: string; body?: string; confirmLabel?: string }) => true)
vi.mock('../state/ui', () => ({
  toast: { info: vi.fn(), success: vi.fn(), error: vi.fn() },
  confirm: (o: any) => confirmMock(o),
  promptText: vi.fn(),
}))

import { StudioController } from './store'
import { lineTag } from './lineStatus'

const seg = (p: Partial<Segment> = {}): Segment =>
  ({
    id: 's1', speaker: 'A', start: 1, end: 3, text: 'hi', translation: 'नमस्ते', speaker_id: 'p1', track_id: null, idx: 0, kind: 'dialogue',
    status: 'audio_rendered', status_reason: '', revision: 1, delivery: {}, voice_override_id: null, speed: 1, gain_db: 0, fx: {},
    overlap_group_id: null, suspect_overlap: false, cut_off_ms: 0, audio_stale: false, active_audio_id: 'A', has_audio: true,
    approved_revision: null, changed_since_approval: false, locked: false, lock_user_id: null, assigned_to: null, confidence: null,
    fit: { band: 'green', est_ms: 1000, slot_ms: 2000, measured_ms: 1000 } as any, extra_translations: {}, activity: '', ...p,
  }) as Segment

function setup(s = seg()) {
  server = new Map([[s.id, s]])
  const ctl = new StudioController('p')
  ctl.set({ segments: [s], loaded: true })
  return ctl
}
/** what the server and the job leave behind when new audio is ready */
function voiceReady(ctl: StudioController, id: string, audio: string) {
  const s = { ...server.get(id)!, active_audio_id: audio, audio_stale: false, activity: '' as const }
  server.set(id, s)
  ctl.replaceSegment(s)
  ctl.set({ jobsRunning: 0 })
}
const flush = () => new Promise((r) => setTimeout(r, 0))
const activations = () => calls.filter((c) => c.path.includes('/activate')).map((c) => c.path.split('/').slice(-2)[0] + (c.body?.stale ? ' (stale)' : ''))

beforeEach(() => {
  calls.length = 0
  confirmMock.mockReset()
  confirmMock.mockResolvedValue(true)
})

describe('undo and redo of new audio', () => {
  it('asks first, then switches back to the earlier take without generating anything', async () => {
    const ctl = setup()
    await ctl.regenerate(['s1'])
    expect(ctl.seg('s1')!.activity).toBe('voicing')
    voiceReady(ctl, 's1', 'B')
    ctl.undo()
    await vi.waitFor(() => expect(ctl.s.canRedo).toBe(true))
    expect(confirmMock).toHaveBeenCalledTimes(1)
    expect(confirmMock.mock.calls[0][0].body).toMatch(/nothing is charged/)
    expect(activations()).toEqual(['A'])
    expect(ctl.seg('s1')!.active_audio_id).toBe('A')
    expect(calls.filter((c) => c.path.endsWith('/regenerate'))).toHaveLength(1) // only the original one

    ctl.redo()
    await vi.waitFor(() => expect(ctl.s.canUndo).toBe(true))
    expect(confirmMock).toHaveBeenCalledTimes(2)
    expect(activations()).toEqual(['A', 'B'])
    expect(ctl.seg('s1')!.active_audio_id).toBe('B')
  })

  it('does nothing when the user says no', async () => {
    const ctl = setup()
    await ctl.regenerate(['s1'])
    voiceReady(ctl, 's1', 'B')
    confirmMock.mockResolvedValue(false)
    ctl.undo()
    await flush()
    await flush()
    expect(activations()).toEqual([])
    expect(ctl.s.canUndo).toBe(true)
    expect(ctl.s.canRedo).toBe(false)
  })

  it('waits while the new audio is still being made', async () => {
    const ctl = setup()
    await ctl.regenerate(['s1'])
    ctl.undo()
    await flush()
    expect(confirmMock).not.toHaveBeenCalled()
    expect(ctl.s.canUndo).toBe(true)
  })

  it('warns that redo costs money when no newer take exists', async () => {
    const ctl = setup()
    await ctl.regenerate(['s1'])
    // the generation failed: the line kept take A
    voiceReady(ctl, 's1', 'A')
    ctl.undo()
    await vi.waitFor(() => expect(ctl.s.canRedo).toBe(true))
    expect(confirmMock.mock.calls[0][0].title).toMatch(/Nothing to undo/)
    ctl.redo()
    await vi.waitFor(() => expect(ctl.s.canUndo).toBe(true))
    expect(confirmMock.mock.calls[1][0].confirmLabel).toMatch(/paid/)
    expect(calls.filter((c) => c.path.endsWith('/regenerate'))).toHaveLength(2)
  })
})

describe('undo of edits', () => {
  it('a trim undo puts back the timing and the audio that still matches it, for free', async () => {
    const ctl = setup()
    ctl.queuePatch('s1', { start: 1.5 })
    await ctl.flushNow()
    expect(ctl.seg('s1')!.audio_stale).toBe(true)
    ctl.undo()
    await vi.waitFor(() => expect(ctl.s.canRedo).toBe(true))
    await vi.waitFor(() => expect(activations()).toEqual(['A']))
    const last = calls.filter((c) => c.method === 'PATCH').pop()!
    expect(last.body.start).toBe(1)
    expect(ctl.seg('s1')!.audio_stale).toBe(false)
    expect(confirmMock).not.toHaveBeenCalled()
  })

  it('an instant tweak (pitch) is undone and redone', async () => {
    const ctl = setup()
    ctl.queuePatch('s1', { fx: { pitch: 2 } })
    ctl.undo()
    await vi.waitFor(() => expect(ctl.s.canRedo).toBe(true))
    expect(ctl.seg('s1')!.fx).toEqual({})
    ctl.redo()
    await vi.waitFor(() => expect(ctl.s.canUndo).toBe(true))
    expect(ctl.seg('s1')!.fx).toEqual({ pitch: 2 })
  })

  it('text edit, then new audio: two undos give back the old text and the old audio', async () => {
    const ctl = setup()
    ctl.queuePatch('s1', { translation: 'नया' })
    await ctl.regenerate(['s1'])
    voiceReady(ctl, 's1', 'B')
    ctl.undo() // the audio: back to A, but A does not match the new text, so it stays marked out of date
    await vi.waitFor(() => expect(activations()).toEqual(['A (stale)']))
    await vi.waitFor(() => expect(ctl.s.canUndo).toBe(true))
    ctl.undo() // the text: A matches again
    await vi.waitFor(() => expect(activations()).toEqual(['A (stale)', 'A']))
    expect(ctl.seg('s1')!.translation).toBe('नमस्ते')
    expect(ctl.seg('s1')!.audio_stale).toBe(false)
  })

  it('replace all is one undo step', async () => {
    const a = seg()
    const b = seg({ id: 's2', start: 5, end: 6, active_audio_id: 'C' })
    server = new Map([
      ['s1', a],
      ['s2', b],
    ])
    const ctl = new StudioController('p')
    ctl.set({ segments: [a, b], loaded: true })
    ctl.patchMany([{ id: 's1', fields: { translation: 'x' } }, { id: 's2', fields: { translation: 'y' } }], 'Replace all')
    ctl.undo()
    await vi.waitFor(() => expect(ctl.s.canRedo).toBe(true))
    expect(ctl.seg('s1')!.translation).toBe('नमस्ते')
    expect(ctl.seg('s2')!.translation).toBe('नमस्ते')
    expect(ctl.s.canUndo).toBe(false)
  })
})

describe('line tag', () => {
  it('shows the running job instead of the saved status', () => {
    expect(lineTag(seg({ activity: 'voicing' }), true).label).toBe('generating voice')
    expect(lineTag(seg({ activity: 'translating', translation: '' }), true).label).toBe('translating')
    expect(lineTag(seg({ activity: 'mixing' }), true).label).toBe('updating mix')
  })
  it('never says audio rendered for out-of-date or missing audio', () => {
    expect(lineTag(seg({ audio_stale: true }), true).label).toBe('audio out of date')
    expect(lineTag(seg({ status: 'approved', audio_stale: true }), true).label).toBe('audio out of date')
    expect(lineTag(seg({ status: 'approved', has_audio: false, active_audio_id: null }), true).label).toBe('no audio yet')
    expect(lineTag(seg({ status: 'approved' }), true).label).toBe('audio rendered')
    expect(lineTag(seg({ translation: '', status: 'draft' }), true).label).toBe('not translated')
    expect(lineTag(seg({ status: 'needs_review' }), true).label).toBe('needs review')
  })
  it('keeps review statuses in linguist modes', () => {
    expect(lineTag(seg({ status: 'in_review', audio_stale: true }), false).label).toBe('in review')
    expect(lineTag(seg({ status: 'audio_rendered', audio_stale: true }), false).label).toBe('audio out of date')
  })
})
