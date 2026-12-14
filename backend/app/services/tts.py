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
    base = get_language(lang).cps
    return voice.cps if voice and voice.cps > 3 else base


def calibrate(voice: Voice | None, text: str, measured_ms: int) -> None:
    if not voice or measured_ms < 300 or not strip_tags(text):  # sound lines have no speaking speed
        return
    obs = len(strip_tags(text)) / (measured_ms / 1000)
    voice.cps = obs if voice.cps < 3 else 0.7 * voice.cps + 0.3 * obs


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
