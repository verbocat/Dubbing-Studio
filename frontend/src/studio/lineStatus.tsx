import { Loader2 } from 'lucide-react'
import type { Segment } from '../lib/types'

export interface LineTag {
  label: string
  tone: '' | 'ok' | 'info' | 'warn' | 'bad'
  /** a job is working on this line right now */
  busy: boolean
  title: string
}

const RAW_TONE: Record<string, LineTag['tone']> = {
  approved: 'ok',
  audio_rendered: 'ok',
  in_review: 'info',
  needs_review: 'warn',
  changes_requested: 'bad',
  rejected: 'bad',
}

/**
 * The one tag a line shows. It says what is true NOW: a running job ("translating", "generating voice") wins over the
 * saved status, and "audio rendered" is only shown when the line really has up-to-date audio.
 */
export function lineTag(seg: Segment, aiOnly: boolean): LineTag {
  if (seg.activity === 'translating') return { label: 'translating', tone: 'info', busy: true, title: 'A new translation is being made for this line.' }
  if (seg.activity === 'voicing') return { label: 'generating voice', tone: 'info', busy: true, title: 'New audio is being made for this line.' }
  if (seg.activity === 'mixing') return { label: 'updating mix', tone: 'info', busy: true, title: 'The new audio is ready and is being placed in the final mix.' }
  const status = String(seg.status)
  if (status === 'needs_review' || status === 'changes_requested' || status === 'rejected') {
    return { label: status.replace(/_/g, ' '), tone: RAW_TONE[status], busy: false, title: seg.status_reason || '' }
  }
  const hasText = !!seg.translation.trim()
  const isSound = seg.kind === 'effort_non_speech'
  if (!hasText && !isSound) return { label: 'not translated', tone: '', busy: false, title: 'This line has no translation yet.' }
  const fresh = seg.has_audio && !seg.audio_stale
  if (!fresh) {
    if (isSound && !hasText) return { label: 'original sound', tone: '', busy: false, title: 'This sound keeps the original audio.' }
    if (aiOnly || status === 'audio_rendered') {
      return seg.has_audio
        ? { label: 'audio out of date', tone: 'warn', busy: false, title: 'The line changed after its audio was made. Press Regenerate to make new audio.' }
        : { label: 'no audio yet', tone: 'warn', busy: false, title: 'Press Regenerate to make audio for this line.' }
    }
  } else if (aiOnly || status === 'audio_rendered' || status === 'approved') {
    // AI only has no approval step, so a line with up-to-date audio is simply done
    return { label: 'audio rendered', tone: 'ok', busy: false, title: 'This line has up-to-date audio.' }
  }
  return { label: status.replace(/_/g, ' '), tone: RAW_TONE[status] ?? '', busy: false, title: seg.status_reason || '' }
}

export function LineStatusBadge({ seg, aiOnly }: { seg: Segment; aiOnly: boolean }) {
  const t = lineTag(seg, aiOnly)
  return (
    <span className={`kt-badge inline-flex items-center gap-1 ${t.tone}`} title={t.title || undefined} data-testid="line-status">
      {t.busy && <Loader2 size={10} className="animate-spin" aria-hidden />}
      {t.label}
    </span>
  )
}

/** Length (ms) the line's fit bar draws. The server pins it when the text is chosen; older servers send no shown_ms. */
export function barMs(seg: Segment): number {
  const f = seg.fit
  if (typeof f.shown_ms === 'number') return f.shown_ms
  return f.measured_ms && !seg.audio_stale ? f.measured_ms : f.est_ms
}
