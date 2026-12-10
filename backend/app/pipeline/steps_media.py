"""Steps 1-6: upload (already stored), extract, separate, transcribe, speakers, segment."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import ff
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
from app.models import MediaAsset, Project, Segment, Speaker, Track
from app.pipeline import segmenter
from app.pipeline.context import Ctx, put_artifact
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
    used: set[str] = {s.voice_id for s in existing.values() if s.voice_id}
    for i, lab in enumerate(labels):
        if lab in existing:
            continue
        sample = " ".join(w.text for w in tr.words if w.speaker == lab)[:300]
        prof = SpeakerProfile()
        if sample:
            try:
                prof = run_connector(llm, "speaker_profile", lambda: llm.speaker_profile(None, sample), units=1, project_id=p.id, job_id=c.job_id)
            except (PermanentError, TransientError) as exc:  # the profile only suggests a voice: never stop the dub for it
                log.warning("speaker profile skipped for %s: %s", lab, exc)
        spk = Speaker(project_id=p.id, label=lab, name=f"Speaker {i + 1}", gender=prof.gender, age=prof.age,
                      notes=prof.tone, color=PALETTE[i % len(PALETTE)])
        v = vsvc.suggest(db, prof.gender, p.dub_lang, used)
        if v:
            spk.voice_id = v.id
            used.add(v.id)
        db.add(spk)
        db.flush()
        db.add(Track(project_id=p.id, name=spk.name, type="main_character", color=spk.color, order=i))
    db.flush()
    # a track dedicated to background voices exists from the start but empty
    if not db.query(Track).filter_by(project_id=p.id, type="background_voices").first():
        db.add(Track(project_id=p.id, name="Background voices", type="background_voices", color="#7a84a6", order=50,
                     gain_db=-6.0, ducks_background=False))
    return {"speakers": len(labels)}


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
