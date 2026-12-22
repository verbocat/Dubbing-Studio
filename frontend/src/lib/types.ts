export type Role = 'admin' | 'coordinator' | 'linguist' | 'viewer'
export interface User {
  id: string
  email: string
  name: string
  role: Role
  active: boolean
}
export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}
export interface Language {
  code: string
  name: string
  script?: string
  cps?: number
  max_cpl?: number
  rtl?: boolean
  spaces?: boolean
  locale?: string
  /** false: Dubbing Studio cannot speak it yet (subtitles only) */
  voice?: boolean
  /** false: Dubbing Studio cannot listen to it yet (cannot be the video's language) */
  transcribe?: boolean
}
export interface SubtitleTrack {
  code: string
  name: string
  kind: 'dub' | 'source' | 'extra'
  ready: boolean
}
export type PipelineState = 'created' | 'processing' | 'in_review' | 'qc_blocked' | 'exported' | 'failed'
export type Mode = 'ai_only' | 'ai_plus_linguist' | 'full_linguist'
export interface Project {
  id: string
  name: string
  mode: Mode
  state: PipelineState
  source_lang: string
  dub_lang: string
  subtitle_langs: string[]
  duration: number
  fps: number
  settings: Record<string, any>
  glossary: { source: string; target: string }[]
  pronunciations: unknown[]
  media: { id: string; status: string; size: number; received: number; name: string; has_video: boolean | null } | null
  segments: number
  approved: number
  role: string
  job: { id: string; status: string; step: string | null; error: string | null } | null
  created_at: string
  updated_at: string
}
export interface Fit {
  band: 'green' | 'amber' | 'red' | 'none'
  est_ms: number
  slot_ms: number
  measured_ms: number
  /** the one length every bar draws: set when the text is chosen, moved at most once more when the new audio is done */
  shown_ms?: number
  rate: number
  tempo: number
  overrun_ms: number
  extend_ms: number
  cps: number
}
export interface Delivery {
  emotion?: string
  intensity?: number
  pace?: string
  volume?: string
  notes?: string
  tags?: string[]
  source?: string
  confidence?: number
}
export type SegStatus =
  | 'draft'
  | 'translated'
  | 'in_review'
  | 'needs_review'
  | 'changes_requested'
  | 'approved'
  | 'audio_rendered'
  | 'rejected'
  | string
/** Instant voice tweaks: no regenerating. pitch in semitones, tempo as a factor, bass and treble in dB. A missing key means "unchanged". */
export interface Fx {
  pitch?: number
  tempo?: number
  bass?: number
  treble?: number
}
export interface Segment {
  id: string
  speaker: string
  start: number
  end: number
  text: string
  translation: string
  speaker_id: string | null
  track_id: string | null
  idx: number
  kind: 'dialogue' | 'background_voice' | 'effort_non_speech'
  status: SegStatus
  status_reason: string
  revision: number
  delivery: Delivery
  voice_override_id: string | null
  speed: number
  gain_db: number
  fx?: Fx
  overlap_group_id: string | null
  suspect_overlap: boolean
  cut_off_ms: number
  audio_stale: boolean
  active_audio_id: string | null
  has_audio: boolean
  approved_revision: number | null
  changed_since_approval: boolean
  locked: boolean
  lock_user_id: string | null
  assigned_to: string | null
  confidence: number | null
  fit: Fit
  extra_translations: Record<string, string>
  /** what a job is doing to this line right now: shown on its tag instead of the saved status */
  activity?: '' | 'translating' | 'voicing' | 'mixing'
}
/** What the whole video is, as the AI read it: every voice is cast to suit it. */
export interface ContentProfile {
  content_type?: string
  animated?: boolean
  audience?: string
  genre?: string
  tone?: string
  summary?: string
  voice_direction?: string
  preferred_use_cases?: string[]
  avoid?: string[]
  unknown?: boolean
}
export interface Speaker {
  id: string
  label: string
  name: string
  gender: string
  age: string
  notes: string
  color: string
  voice_id: string | null
  voice: { id: string; name: string; provider: string; source: string } | null
  voice_locked: boolean
  settings: Record<string, any>
  voice_match?: { auto: boolean; score: number; reasons: string[]; voice: string } | null
  consent: boolean | null
  /** how sure the app is about gender and age, and what told it */
  profile?: {
    confidence: number
    evidence: string
    source: 'ai' | 'pitch' | 'manual'
    needs_confirmation: boolean
    /** who they are in the story, from the script: "school teacher" */
    profession?: string
    /** the sound of the voice: "high, bright, fast" */
    voice_style?: string
    /** one sentence describing the ideal dub voice */
    casting_brief?: string
    /** their part in the story: "strict teacher, comic foil" */
    role?: string
    /** how the original actor sounds */
    source_voice?: string
    /** plain warnings from the speaker's own audio: too little speech, a voice that does not fit the gender or age,
     *  two people joined into one speaker */
    checks?: string[]
  } | null
  /** the lines were written for a different gender than the one set now */
  retranslate_needed?: boolean
  /** the voice "Pick best voices automatically" suggests, not applied until "Use this voice" */
  voice_proposal?: {
    voice: { id: string; name: string; provider: string; source: string; in_account: boolean }
    score: number | null
    reasons: string[]
    same_as_current: boolean
    /** the suggestion is already the voice, but this many lines still play older audio */
    lines_need_audio?: number
  } | null
}
export interface Track {
  id: string
  name: string
  type: string
  color: string
  order: number
  gain_db: number
  pan: number
  mute: boolean
  solo: boolean
  locked: boolean
  ducks_background: boolean
  fx: Record<string, any>
  segments: number
}
export interface Voice {
  id: string
  provider: string
  name: string
  languages: string[]
  gender: string
  age: string
  accent: string
  preview_url: string | null
  licence: string
  caps: Record<string, any>
  source: 'library' | 'clone' | string
  in_account: boolean
  usable?: boolean
  project_id: string | null
  owner_id: string | null
  shared: boolean
  favourite: boolean
  tags: string[]
  notes: string
  consent: boolean
  consent_id: string | null
  last_used: string | null
  created_at: string
  projects_using: number
  spend_usd: number
}
export interface QcIssue {
  id: string
  segment_id: string | null
  area: string
  check: string
  severity: 'blocker' | 'major' | 'minor' | 'info'
  at: number
  message: string
  fix: string
  status: string
  waive_reason: string
}
export interface StepInfo {
  index: number
  step: string
  label: string
  status: string
  progress: number
  message: string
}
export interface StepsResponse {
  job: { id: string; status: string; error: string | null } | null
  steps: StepInfo[]
  state: PipelineState
}
export interface Comment {
  id: string
  segment_id: string | null
  user_id: string
  user: string
  body: string
  kind: string
  parent_id: string | null
  resolved: boolean
  at: number | null
  created_at: string
}
export interface Take {
  id: string
  audio_id: string
  label: string
  source: string
  duration: number
  active: boolean
  url: string
  created_at: string
}
export interface DiffOp {
  op?: string
  type?: string
  text?: string
  [k: string]: unknown
}
export interface Revision {
  revision: number
  user_id: string
  before: Record<string, any>
  after: Record<string, any>
  reason: string
  created_at: string
  diff: DiffOp[]
}
export interface MediaUrls {
  video?: string
  original_audio?: string
  vocals?: string
  background?: string
  mix?: string
  dialogue?: string
}
export interface Cue {
  start: number
  end: number
  text: string
}
