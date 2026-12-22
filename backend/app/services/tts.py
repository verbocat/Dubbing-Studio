"""Voice generation: cache, clip post-processing, calibration, versions (takes)."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import ff
from app.connectors import registry
from app.connectors.base import Delivery, TTSRequest, TTSResult, content_hash, run_connector
from app.core.config import get_settings
from app.core.text import strip_tags
from app.core.timebase import SR
from app.models import Project, Segment, SegmentAudio, Speaker, Take, Voice
from app.models.core import now
from app.services import delivery as dsvc
from app.services.common import pkey
from app.services.languages import get_language
from app.storage.local import get_storage


def voice_for(db: Session, seg: Segment, spk: Speaker | None) -> Voice | None:
    vid = seg.voice_override_id or (spk.voice_id if spk else None)
    return db.get(Voice, vid) if vid else None


def cps_for(voice: Voice | None, lang: str) -> float:
    """Speaking speed for this voice in this language. Characters per second differ hugely between languages (Chinese
    about 5, Spanish about 16), so a voice is calibrated per language. An old single value is only trusted when it is
    plausible for the language (it was measured on whatever language that voice spoke first)."""
    base = get_language(lang).cps
    if not voice:
        return base
    by_lang = (voice.caps or {}).get("cps_by_lang") or {}
    got = by_lang.get(get_language(lang).code)
    if isinstance(got, (int, float)) and 0.4 * base <= got <= 2.5 * base:  # outside this a clip was broken, not the speaker's pace
        return float(got)
    if not by_lang and voice.cps > 3 and 0.6 * base <= voice.cps <= 1.6 * base:
        return voice.cps
    return base


# Spoken syllables per character, by script: only a first guess for a voice that has not spoken this language yet
# (measured on the studio's own lines; a voice's real rate replaces it after its first clips, see calibrate).
_SYL_PER_CHAR = {"Devanagari": 0.37, "Bengali": 0.37, "Gurmukhi": 0.37, "Gujarati": 0.37, "Oriya": 0.37, "Tamil": 0.33,
                 "Telugu": 0.35, "Kannada": 0.35, "Malayalam": 0.33, "Latin": 0.27, "Cyrillic": 0.29, "Cyrillic or Latin": 0.28, "Greek": 0.3,
                 "Han": 0.95, "Japanese": 0.95, "Hangul": 0.95, "Armenian": 0.3, "Georgian": 0.3, "Myanmar": 0.5, "Arabic": 0.45, "Hebrew": 0.45, "Thai": 0.5}


def sps_for(voice: Voice | None, lang: str) -> float:
    """Spoken syllables per second for this voice in this language (the unit the dubbing engine sizes lines in).
    A measured rate wins; otherwise the voice's characters per second turned into syllables. TTS voices speak far
    slower than people in natural talk (Hindi voices here: 3.7-5 syllables/s, people: about 6.4), so a line sized for
    natural speech comes out too long for the voice."""
    L = get_language(lang)
    got = ((voice.caps or {}).get("sps_by_lang") or {}).get(L.code) if voice else None
    if isinstance(got, (int, float)) and 1.5 <= got <= 12:
        return float(got)
    return round(cps_for(voice, lang) * _SYL_PER_CHAR.get(L.script, 0.33), 2)


PACE_MIN, PACE_MAX = 0.85, 1.15  # the voice's own speaking speed setting: within +-15 % it still sounds natural


def speech_end_ms(seg: Segment) -> int:
    """When the original speech of a line ends, in ms from the line start (last word; the slot end without words)."""
    ends = [int(w["end_ms"]) for w in seg.words or [] if isinstance(w, dict) and "end_ms" in w]
    return max(1, (max(ends) if ends else seg.end_ms) - seg.start_ms)


def predict_ms(voice: Voice | None, text: str, lang: str, pace: float = 1.0) -> int:
    """How long this voice takes to say the text at a pace (1.0 = its normal speed), from its measured syllable rate."""
    from app.core.syllables import count as syllables

    n = syllables(strip_tags(text or ""), get_language(lang).code)
    return int(n / max(sps_for(voice, lang), 0.5) / max(pace, 0.1) * 1000)


def pace_to_fit(length_at_1_ms: int, target_ms: int) -> float:
    """The pace at which a line of this length (at normal speed) ends when the original speech ends, kept natural."""
    if length_at_1_ms <= 0 or target_ms <= 0:
        return 1.0
    return round(max(PACE_MIN, min(PACE_MAX, length_at_1_ms / target_ms)), 3)


def auto_pace(seg: Segment, voice: Voice | None, lang: str) -> float:
    """The pace a new voice clip is asked for: the one at which the predicted dub ends with the original speech.
    A pace a person set (Speed) always wins; small differences (< 0.25 s) are left at normal speed."""
    if (seg.speed or 1.0) != 1.0 or seg.kind != "dialogue" or not strip_tags(seg.translation or ""):
        return max(0.7, min(1.25, seg.speed or 1.0))
    pred, target = predict_ms(voice, seg.translation, lang), speech_end_ms(seg)
    if abs(pred - target) < 250:
        return 1.0
    return pace_to_fit(pred, target)


def calibrate(voice: Voice | None, text: str, measured_ms: int, lang: str = "", rate: float = 1.0) -> None:
    if not voice or measured_ms < 300 or not strip_tags(text):  # sound lines have no speaking speed
        return
    obs = len(strip_tags(text)) / (measured_ms / 1000)
    voice.cps = obs if voice.cps < 3 else 0.7 * voice.cps + 0.3 * obs
    if lang:
        code = get_language(lang).code
        caps = dict(voice.caps or {})
        by_lang = dict(caps.get("cps_by_lang") or {})
        old = by_lang.get(code)
        by_lang[code] = round(obs if not isinstance(old, (int, float)) or old <= 0.5 else 0.7 * old + 0.3 * obs, 3)
        caps["cps_by_lang"] = by_lang
        from app.core.syllables import count as syllables

        n = syllables(strip_tags(text), code)
        if n >= 3 and measured_ms >= 800:  # very short clips say little about the pace
            sobs = n / (measured_ms / 1000) / max(rate or 1.0, 0.5)  # the pace the voice has at normal speed
            if 1.5 <= sobs <= 12:
                sby = dict(caps.get("sps_by_lang") or {})
                old = sby.get(code)
                sby[code] = round(sobs if not isinstance(old, (int, float)) else 0.7 * old + 0.3 * sobs, 3)
                caps["sps_by_lang"] = sby
        voice.caps = caps  # a new dict, so the JSON column is saved


def _enc(res: TTSResult) -> bytes:
    side = Path(res.wav_path + ".txt")
    meta = {"duration_ms": res.duration_ms, "applied_rate": res.applied_rate, "sent_text": res.sent_text,
            "side": side.read_text(encoding="utf-8") if side.exists() else None}
    head = json.dumps(meta).encode()
    return len(head).to_bytes(4, "big") + head + Path(res.wav_path).read_bytes()


def _dec(b: bytes) -> TTSResult:
    n = int.from_bytes(b[:4], "big")
    meta = json.loads(b[4:4 + n])
    p = get_settings().tmp_dir / f"{uuid.uuid4().hex}.wav"
    p.write_bytes(b[4 + n:])
    if meta.get("side") is not None:
        Path(str(p) + ".txt").write_text(meta["side"], encoding="utf-8")
    return TTSResult(wav_path=str(p), duration_ms=meta["duration_ms"], applied_rate=meta["applied_rate"], sent_text=meta["sent_text"])


def synth(project: Project, text: str, voice: Voice, delivery: Delivery | None, rate: float, *, job_id: str | None = None,
          provider: str | None = None) -> TTSResult:
    tts = registry.get("tts", provider)
    req = TTSRequest(text=text, language=project.dub_lang, voice_id=voice.provider_voice_id,
                     model=(project.settings or {}).get("tts_model", ""), delivery=delivery, rate=rate,
                     pronunciations=project.pronunciations or [])
    key = content_hash(tts.name, req.model, req.voice_id, req.language, req.text, req.rate,
                       delivery.model_dump() if delivery else None, req.pronunciations, "tone2")
    tmp = str(get_settings().tmp_dir / f"{uuid.uuid4().hex}.wav")
    return run_connector(tts, "synthesize", lambda: tts.synthesize(req, tmp), cache_key=key, units=len(strip_tags(text)) or len(text),
                         project_id=project.id, job_id=job_id, encode=_enc, decode=_dec)


def store_clip(db: Session, project: Project, seg: Segment, res: TTSResult, voice: Voice, *, text: str, provider: str,
               tempo_factor: float = 1.0, source: str = "tts", label: str = "") -> SegmentAudio:
    """Post-process (trim silence, fade edges, optional tempo), store as a versioned segment_audio + take."""
    x = ff.read_wav(res.wav_path, SR)
    side = Path(res.wav_path + ".txt")
    if x.shape[1] > 1:
        x = x.mean(axis=1, keepdims=True)
    x = ff.trim_silence(x)
    if abs(tempo_factor - 1.0) > 1e-3:
        x = ff.tempo(x, tempo_factor)
    x = ff.fade_edges(x, 8)
    aid = uuid.uuid4().hex[:16]
    key = pkey(project.id, "seg", seg.id, f"{aid}.wav")
    st = get_storage()
    p = st.ensure_parent(key)
    ff.write_wav(p, x)
    if side.exists():
        Path(str(p) + ".txt").write_text(side.read_text(encoding="utf-8"), encoding="utf-8")
        side.unlink()
    Path(res.wav_path).unlink(missing_ok=True)
    dur = int(len(x) * 1000 / SR)
    a = SegmentAudio(id=aid, segment_id=seg.id, storage_key=key, source=source, duration_ms=dur,
                     text_hash=content_hash(text), voice_id=voice.id, provider=provider,
                     meta={"tempo": tempo_factor, "rate": res.applied_rate, "sent_text": res.sent_text})
    db.add(a)
    db.add(Take(segment_id=seg.id, audio_id=aid, label=label or f"take {db.query(Take).filter_by(segment_id=seg.id).count() + 1}"))
    voice.last_used = now()
    return a


def text_for_tts(seg: Segment) -> str:
    return strip_tags(seg.translation) if False else seg.translation


def delivery_for(seg: Segment) -> Delivery:
    return dsvc.effective(seg.delivery)
