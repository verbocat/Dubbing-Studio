"""Steps 1-6: upload (already stored), extract, separate, transcribe, speakers, segment."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import ff
from app.audio.pitch import median_pitch, profile_from_pitch
from app.connectors import registry
from app.connectors.base import (
    PermanentError,
    SpeakerProfile,
    TranscriptResult,
    TransientError,
    content_hash,
    run_connector,
)
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import MediaAsset, Project, Segment, Speaker, Track, Voice
from app.pipeline import segmenter
from app.pipeline.context import Ctx, put_artifact
from app.services import voice_match as vmatch
from app.services import voices as vsvc
from app.services.common import pkey
from app.services.status import transition
from app.storage.local import get_storage

PALETTE = ["#5b6cff", "#10b981", "#f5b84a", "#ff6b81", "#8a3ffc", "#22d3ee", "#f97316", "#a3e635"]

log = logging.getLogger("pipeline")


def work(pid: str, name: str) -> str:
    return pkey(pid, "work", name)


def h_extract(db: Session, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    a = db.get(MediaAsset, p.media_asset_id) if p.media_asset_id else None
    if not a or a.status != "ready":
        raise ApiError(400, "Upload a video or audio file before starting.", "no_media")
    return content_hash("extract", a.storage_key, a.size)


def run_extract(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    a = db.get(MediaAsset, p.media_asset_id)
    st = get_storage()
    src = str(st.path(a.storage_key))
    info = ff.probe(src)
    p.duration_ms, p.fps, p.start_offset_ms = info["duration_ms"], info["fps"], info["start_offset_ms"]
    p.settings = {**(p.settings or {}), "vfr": info["vfr"], "has_video": info["has_video"],
                  "width": info["width"], "height": info["height"]}
    a48, a16 = st.ensure_parent(work(p.id, "audio48.wav")), st.ensure_parent(work(p.id, "audio16.wav"))
    c.progress(0.1, "Extracting stereo audio")
    ff.extract_audio(src, str(a48), 48000, 2, cancelled=c.cancelled)
    c.progress(0.6, "Extracting speech audio")
    ff.extract_audio(src, str(a16), 16000, 1, cancelled=c.cancelled)
    # keep timeline length exactly equal to the extracted audio length
    p.duration_ms = ff.duration_ms(a48)
    put_artifact(db, p.id, "extract", "audio48", work(p.id, "audio48.wav"), c.chain)
    put_artifact(db, p.id, "extract", "audio16", work(p.id, "audio16.wav"), c.chain)
    return {"duration_ms": p.duration_ms}


def h_separate(db: Session, c: Ctx) -> str:
    sep = registry.get("separation")
    return content_hash("separate", c.chain, sep.name, sep.cfg)


def run_separate(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    st = get_storage()
    sep = registry.get("separation")
    src = str(st.path(work(p.id, "audio48.wav")))
    out = str(st.path(work(p.id, "sep")))
    res = run_connector(sep, "separate", lambda: sep.separate(src, out, lambda f: c.progress(f, "Separating voice and background"), c.cancelled),
                        units=p.duration_ms / 1000, project_id=p.id, job_id=c.job_id, retries=2)
    for key, path in (("vocals", res.vocals), ("background", res.background)):
        rel = work(p.id, f"sep/{Path(path).name}")
        put_artifact(db, p.id, "separate", key, rel, c.chain, {"device": res.device})
    return {"device": res.device}


def h_transcribe(db: Session, c: Ctx) -> str:
    t = registry.get("transcription")
    p = db.get(Project, c.project_id)
    return content_hash("transcribe", c.chain, t.name, p.source_lang)


def run_transcribe(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    st = get_storage()
    t = registry.get("transcription")
    voc = str(st.path(work(p.id, "sep/vocals.wav")))
    a16 = st.ensure_parent(work(p.id, "voice16.wav"))
    ff.extract_audio(voc, str(a16), 16000, 1, cancelled=c.cancelled)
    c.progress(0.3, "Transcribing")
    res: TranscriptResult = run_connector(
        t, "transcribe", lambda: t.transcribe(str(a16), p.source_lang, True), cache_key=content_hash(c.chain, t.name, p.source_lang),
        units=p.duration_ms / 1000, project_id=p.id, job_id=c.job_id,
        encode=lambda r: r.model_dump_json().encode(), decode=lambda b: TranscriptResult.model_validate_json(b))
    key = work(p.id, "transcript.json")
    st.write_bytes(key, res.model_dump_json().encode())
    put_artifact(db, p.id, "transcribe", "transcript", key, c.chain, {"words": len(res.words), "diarized": res.has_diarization})
    return {"words": len(res.words)}


def _load_transcript(db, pid) -> TranscriptResult:
    return TranscriptResult.model_validate_json(get_storage().path(work(pid, "transcript.json")).read_bytes())


def h_speakers(db, c: Ctx) -> str:
    return content_hash("speakers", c.chain)


def _voice_sample(p: Project, words: list, label: str, max_s: float = 20.0) -> str | None:
    """Up to ~20 s of this speaker's own voice, cut from the separated vocals, so age and gender are judged by ear."""
    path = get_storage().path(work(p.id, "sep/vocals.wav"))
    if not path.exists():
        return None
    runs: list[list[int]] = []
    for w in sorted((w for w in words if w.speaker == label), key=lambda w: w.start_ms):
        if runs and w.start_ms - runs[-1][1] < 400:
            runs[-1][1] = max(runs[-1][1], w.end_ms)
        else:
            runs.append([w.start_ms, w.end_ms])
    runs.sort(key=lambda r: r[0] - r[1])  # longest runs first
    parts, total = [], 0.0
    for a, b in runs:
        if total >= max_s:
            break
        parts.append(ff.read_slice(path, a, min(b, a + 8000)))
        total += (b - a) / 1000
    if not parts or total < 1.0:
        return None
    import numpy as np

    out = get_settings().tmp_dir / f"spk_{p.id}_{label}.wav"
    ff.write_wav(str(out), np.concatenate(parts, axis=0))
    return str(out)


def _runs(words: list, label: str) -> list[list[int]]:
    """This speaker's talking runs as [start_ms, end_ms], longest first."""
    runs: list[list[int]] = []
    for w in sorted((w for w in words if w.speaker == label), key=lambda w: w.start_ms):
        if runs and w.start_ms - runs[-1][1] < 400:
            runs[-1][1] = max(runs[-1][1], w.end_ms)
        else:
            runs.append([w.start_ms, w.end_ms])
    runs.sort(key=lambda r: r[0] - r[1])
    return runs


def _speaker_clips(p: Project, words: list, label: str, max_clips: int = 2, max_s: float = 6.0) -> list[str]:
    """Small, low-quality video clips (with sound) of this speaker talking, so the AI can SEE who is speaking: a cartoon boy is
    obvious on screen even when a child's voice is not. Empty when the file has no picture."""
    from sqlalchemy.orm import object_session

    if not (p.settings or {}).get("has_video", True):
        return []
    db = object_session(p)
    asset = db.get(MediaAsset, p.media_asset_id) if db and p.media_asset_id else None
    if not asset:
        return []
    src = str(get_storage().path(asset.storage_key))
    out: list[str] = []
    for n, (a, b) in enumerate(_runs(words, label)):
        if len(out) >= max_clips or (b - a) < 1200:
            continue
        dest = get_settings().tmp_dir / f"clip_{p.id}_{label}_{n}.mp4"
        try:
            ff.ffmpeg(["-ss", f"{max(0, a - 150) / 1000:.2f}", "-t", f"{min(b - a + 150, int(max_s * 1000)) / 1000:.2f}", "-i", src,
                       "-vf", "scale=-2:320,fps=6", "-c:v", "libx264", "-crf", "34", "-preset", "veryfast", "-c:a", "aac", "-ac", "1",
                       "-ar", "16000", "-b:a", "32k", str(dest)], timeout=120)
            if dest.exists() and dest.stat().st_size > 0:
                out.append(str(dest))
        except Exception as exc:  # noqa: BLE001  no picture is fine: the voice and the words still tell a lot
            log.warning("video clip skipped for %s: %s", label, exc)
    return out


def _dialogue_context(words: list, limit: int = 3000) -> str:
    """The conversation as 'speaker_0: text' lines: how the others address someone (names, he/she) settles gender."""
    lines: list[str] = []
    cur, buf = None, []
    for w in sorted(words, key=lambda w: w.start_ms):
        if w.speaker != cur and buf:
            lines.append(f"{cur}: {' '.join(buf)}")
            buf = []
        cur = w.speaker
        buf.append(w.text)
    if buf:
        lines.append(f"{cur}: {' '.join(buf)}")
    text = "\n".join(lines)
    return text[:limit]


def describe_speaker(p: Project, tr, label: str, job_id: str | None = None) -> SpeakerProfile:
    """Gender, age group and tone of one speaker: the AI hears the voice, SEES the speaker and reads the whole conversation
    (a child's gender is hard to hear). It says how sure it is, and an unsure answer is flagged for the user to confirm."""
    sample = " ".join(w.text for w in tr.words if w.speaker == label)[:300]
    if not sample:
        return SpeakerProfile()
    llm = registry.get("llm")
    audio, clips = None, []
    try:
        audio = _voice_sample(p, tr.words, label)
    except Exception as exc:  # noqa: BLE001  no audio sample: the profile falls back to the words alone
        log.warning("voice sample skipped for %s: %s", label, exc)
    try:
        clips = _speaker_clips(p, tr.words, label)
    except Exception as exc:  # noqa: BLE001
        log.warning("video clips skipped for %s: %s", label, exc)
    context = _dialogue_context(tr.words).replace(label + ":", f"{label} (the speaker to describe):")
    prof = SpeakerProfile()
    try:
        prof = run_connector(llm, "speaker_profile", lambda: llm.speaker_profile(audio, sample, context, clips), units=1, project_id=p.id, job_id=job_id)
        if (prof.gender or prof.age) and not prof.confidence:
            prof.confidence = 0.6  # the AI did not say how sure it is
    except (PermanentError, TransientError) as exc:  # the profile only guides the voice choice: never stop the dub for it
        log.warning("speaker profile skipped for %s: %s", label, exc)
    try:
        if audio and not (prof.gender and prof.age):
            # the AI helper could not (or only partly) judge this voice: fall back to the pitch of the voice itself,
            # so the voice is never chosen blind (a child must not end up with a grown man's voice)
            g, a = profile_from_pitch(median_pitch(audio))
            if g or a:
                log.info("speaker %s judged from voice pitch: %s %s", label, g or "?", a or "?")
                prof = SpeakerProfile(gender=prof.gender or g, age=prof.age or a, tone=prof.tone, confidence=min(prof.confidence or 0.4, 0.4),
                                      evidence=prof.evidence or "judged from the pitch of the voice only", source="pitch")
    except Exception as exc:  # noqa: BLE001  a failed guess must never stop the dub
        log.warning("pitch fallback skipped for %s: %s", label, exc)
    finally:
        for f in [audio, *clips]:
            if f:
                Path(f).unlink(missing_ok=True)
    return prof


def store_profile(s: Speaker, prof: SpeakerProfile) -> None:
    """Save what was judged, how sure it was, and whether the user should confirm it."""
    s.gender, s.age = prof.gender or s.gender, prof.age or s.age
    s.notes = prof.tone or s.notes
    unsure = (not prof.gender) or prof.confidence < 0.75 or prof.source == "pitch"
    s.settings = {**(s.settings or {}), "profile": {"confidence": round(prof.confidence, 2), "evidence": prof.evidence,
                                                    "source": prof.source or "ai", "needs_confirmation": bool(unsure)}}


def run_speakers(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    tr = _load_transcript(db, p.id)
    labels = sorted({w.speaker for w in tr.words}) or ["speaker_0"]
    if not tr.has_diarization:
        labels = ["speaker_0"]
        p.settings = {**(p.settings or {}), "no_diarization": True}
    vsvc.sync_catalog(db, p.dub_lang)
    db.flush()
    llm = registry.get("llm")
    existing = {s.label: s for s in db.query(Speaker).filter_by(project_id=p.id).all()}
    fresh: list[Speaker] = []
    for i, lab in enumerate(labels):
        if lab in existing:
            continue
        prof = describe_speaker(p, tr, lab, c.job_id)
        spk = Speaker(project_id=p.id, label=lab, name=f"Speaker {i + 1}", color=PALETTE[i % len(PALETTE)])
        store_profile(spk, prof)
        db.add(spk)
        db.flush()
        fresh.append(spk)
        db.add(Track(project_id=p.id, name=spk.name, type="main_character", color=spk.color, order=i))
    db.flush()
    # a speaker who was cast blind earlier (no gender or age known, e.g. the AI helper was down) is judged again
    blind = [s for s in existing.values() if not s.voice_locked and not s.gender and not s.age]
    for s in blind:
        prof = describe_speaker(p, tr, s.label, c.job_id)
        if prof.gender or prof.age:
            store_profile(s, prof)
    # cast new speakers together, and re-cast any whose voice belongs to a service that is no longer switched on
    stale = [s for s in existing.values() if not s.voice_locked and not (s.voice_id and (v := db.get(Voice, s.voice_id)) and vsvc.usable(v))]
    again = [s for s in blind if (s.gender or s.age) and s not in stale]
    todo = fresh + stale + again
    lib = vmatch.wants_library(p) and bool(todo)
    if lib:
        vmatch.search_library(db, p, todo)  # native voices for the target language; only a voice that is really chosen is added
    cast = vmatch.auto_assign(db, p, todo, include_library=lib)
    for r in cast:
        log.info("voice for %s: %s (%s)", r["name"], (r["voice"] or {}).get("name"), "; ".join(r["reasons"]))
    db.flush()
    # a track dedicated to background voices exists from the start but empty
    if not db.query(Track).filter_by(project_id=p.id, type="background_voices").first():
        db.add(Track(project_id=p.id, name="Background voices", type="background_voices", color="#7a84a6", order=50,
                     gain_db=-6.0, ducks_background=False))
    return {"speakers": len(labels), "cast": [{"speaker": r["name"], "voice": (r["voice"] or {}).get("name")} for r in cast]}


def h_segment(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    return content_hash("segment", c.chain, (p.settings or {}).get("segmenter"))


def run_segment(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    tr = _load_transcript(db, p.id)
    cfg = segmenter.SegConfig(**((p.settings or {}).get("segmenter") or {}))
    spk_by_label = {s.label: s for s in db.query(Speaker).filter_by(project_id=p.id).all()}
    track_by_spk = {}
    for s in spk_by_label.values():
        t = db.query(Track).filter_by(project_id=p.id, name=s.name, type="main_character").first()
        track_by_spk[s.id] = t.id if t else None
    db.query(Segment).filter_by(project_id=p.id).delete()
    db.flush()
    drafts = segmenter.segment(tr.words, cfg)
    ov = tr.overlaps
    n = 0
    for d in drafts:
        spk = spk_by_label.get(d.speaker) or next(iter(spk_by_label.values()), None)
        seg = Segment(project_id=p.id, speaker_id=spk.id if spk else None, track_id=track_by_spk.get(spk.id) if spk else None,
                      idx=n, start_ms=d.start_ms, end_ms=min(d.end_ms, p.duration_ms) if p.duration_ms else d.end_ms,
                      text=d.text, status="draft", confidence=min((w.confidence for w in d.words), default=1.0),
                      words=[w.model_dump() for w in d.words], suspect_overlap=d.suspect or any(a < d.end_ms and b > d.start_ms for a, b in ov))
        db.add(seg)
        n += 1
    # non-speech events: never silently dropped; default rule keeps the original sound
    rules = p.non_speech_rules or {}
    for e in tr.events:
        rule = rules.get(e.label.strip("()[] ").lower(), rules.get("default", "leave"))
        near = min((x for x in drafts), key=lambda x: min(abs(x.start_ms - e.end_ms), abs(x.end_ms - e.start_ms)), default=None)
        spk = spk_by_label.get(near.speaker) if near else None  # the nearest speaker owns the sound, so it can get a voice
        seg = Segment(project_id=p.id, idx=n, start_ms=e.start_ms, end_ms=max(e.end_ms, e.start_ms + 100), text=e.label,
                      speaker_id=spk.id if spk else None, track_id=track_by_spk.get(spk.id) if spk else None,
                      translation=e.label if rule == "dub" else "", kind="effort_non_speech",
                      status="approved", status_reason=f"non-speech: {rule}", audio_stale=False)
        db.add(seg)
        n += 1
    db.flush()
    for i, s in enumerate(db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms, Segment.end_ms)):
        s.idx = i
    return {"segments": n}


_ = (json, get_settings, transition)
