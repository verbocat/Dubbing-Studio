import { useState } from 'react'
import { Library } from 'lucide-react'
import { useSel } from '../lib/store'
import type { Voice } from '../lib/types'
import VoicePicker from '../components/VoicePicker'
import { useStudio } from './store'
import { loadMyVoices } from './bits'

/** "Browse all ElevenLabs voices": opens the voice picker with the whole library. A library voice is added to the account when chosen. */
export function LibraryVoiceButton({ onPick, current, segmentId }: { onPick: (v: Voice) => void | Promise<void>; current?: string | null; segmentId?: string }) {
  const ctl = useStudio()
  const lang = useSel(ctl.store, (s) => s.project?.dub_lang ?? 'hi')
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" className="kt-btn sm mt-1" onClick={() => setOpen(true)}>
        <Library size={13} aria-hidden /> Browse the whole voice library
      </button>
      {open && (
        <VoicePicker
          title="Choose a voice"
          language={lang}
          segmentId={segmentId}
          current={current}
          onClose={() => setOpen(false)}
          onPick={async (v) => {
            await onPick(v)
            await loadMyVoices(true)
            setOpen(false)
          }}
        />
      )}
    </>
  )
}
