/**
 * Users only ever see Dubbing Studio / Noun branding, never the outside services behind it.
 * Connector and provider ids (elevenlabs_tts, gemini, ...) stay in data; this turns them into names for the screen.
 * Keep in step with backend/app/core/brand.py LABELS.
 */
const LABELS: Record<string, string> = {
  fake: 'Built-in test service (free)',
  local_demucs: 'Studio voice separation',
  local_inworld: 'Studio voice separation (alternative)',
  remote_http: 'Remote voice separation',
  elevenlabs_scribe: 'Studio transcription',
  google_stt: 'Studio transcription (alternative)',
  centroid: 'Centroid translation',
  centroid_dub: 'Centroid dubbing engine',
  google_translate: 'Studio translation (alternative)',
  gemini: 'Studio AI helper',
  elevenlabs_tts: 'Studio voice engine',
  google_tts: 'Studio voice engine (alternative)',
  elevenlabs_voices: 'Studio voice library',
  elevenlabs: 'Studio voice library',
  google_voices: 'Studio voice library (alternative)',
  google: 'Studio voice library (alternative)',
}

const VENDOR = /eleven|gemini|google|demucs|scribe|inworld|openai|whisper|chirp/i

/** 'elevenlabs_tts' or 'tts:elevenlabs_tts' -> 'Studio voice engine'. Unknown ids that name an outside service become a neutral word. */
export function serviceLabel(id: string | null | undefined): string {
  const n = (id ?? '').trim()
  if (!n) return ''
  const base = n.split(':').pop() ?? n
  if (LABELS[n]) return LABELS[n]
  if (LABELS[base]) return LABELS[base]
  return VENDOR.test(n) ? 'Studio service' : n
}
