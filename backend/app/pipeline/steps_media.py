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
    SpeakerProfile,
    TranscriptResult,
    content_hash,
    run_connector,
)
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import MediaAsset, Project, Segment, Speaker, Track, Voice
from app.pipeline import segmenter
from app.pipeline.context import Ctx, put_artifact
from app.services import sounds
from app.services import voice_match as vmatch
from app.services import voices as vsvc
from app.services.common import pkey
from app.services.languages import AUTO, normalize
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
    return content_hash("transcribe", c.chain, t.name, _asked_lang(p), _split_setting(t))


def _split_setting(t) -> float | None:
    """How sensitive the speaker split is (connectors.yaml): a different setting must give a new transcript, not the cached one."""
    return (getattr(t, "cfg", None) or {}).get("diarization_threshold")


def _asked_lang(p: Project) -> str:
    """The source language the user picked: "auto" stays "auto" after detection, so a re-run does not transcribe again."""
    return AUTO if (p.settings or {}).get("auto_source") else p.source_lang


def run_transcribe(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    st = get_storage()
    t = registry.get("transcription")
    voc = str(st.path(work(p.id, "sep/vocals.wav")))
    a16 = st.ensure_parent(work(p.id, "voice16.wav"))
    ff.extract_audio(voc, str(a16), 16000, 1, cancelled=c.cancelled)
    c.progress(0.3, "Transcribing")
    asked = _asked_lang(p)
    res: TranscriptResult = run_connector(
        t, "transcribe", lambda: t.transcribe(str(a16), "" if asked == AUTO else asked, True), cache_key=content_hash(c.chain, t.name, asked, _split_setting(t)),
        units=p.duration_ms / 1000, project_id=p.id, job_id=c.job_id,
        encode=lambda r: r.model_dump_json().encode(), decode=lambda b: TranscriptResult.model_validate_json(b))
    key = work(p.id, "transcript.json")
    st.write_bytes(key, res.model_dump_json().encode())
    put_artifact(db, p.id, "transcribe", "transcript", key, c.chain, {"words": len(res.words), "diarized": res.has_diarization})
    found = normalize(res.language)
    if asked == AUTO and found and found != AUTO:  # the service told us what is spoken: translation and subtitles use it
        p.source_lang = found
        p.subtitle_langs = [x for x in (p.subtitle_langs or []) if x != found]
    return {"words": len(res.words), "language": found or asked}


def _load_transcript(db, pid) -> TranscriptResult:
    return TranscriptResult.model_validate_json(get_storage().path(work(pid, "transcript.json")).read_bytes())


def h_speakers(db, c: Ctx) -> str:
    return content_hash("speakers", c.chain)


SAMPLE_SR = 16000  # the AI helper hears audio at 16 kHz mono anyway (Gemini audio docs): a bigger file only takes longer to send


def _voice_sample(p: Project | str, words: list, label: str, max_s: float = 20.0, min_s: float = 1.0, events: list | None = None) -> str | None:
    """Up to ~20 s of this speaker's own voice, cut from the separated vocals, so age and gender are judged by ear.
    p is the project or its id (several speakers are judged at once, away from the database). Only words nobody else talks
    over, outside sound tags (events: laughs...), so the sample is this one person (speaker_check.clean_words)."""
    from app.services.speaker_check import clean_words

    pid = p if isinstance(p, str) else p.id
    path = get_storage().path(work(pid, "sep/vocals.wav"))
    if not path.exists():
        return None
    words = clean_words(words, label, events)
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
        parts.append(ff.read_slice(path, a, min(b, a + 8000), sr=SAMPLE_SR))
        total += (b - a) / 1000
    if not parts or total < min_s:
        return None
    import numpy as np

    out = get_settings().tmp_dir / f"spk_{pid}_{label}.wav"
    ff.write_wav(str(out), np.concatenate(parts, axis=0), sr=SAMPLE_SR)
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
    return _speaker_clips_of(_video_src(p), p.id, words, label, max_clips, max_s)


def _video_src(p: Project) -> str | None:
    """The uploaded file, when it has a picture (None for audio only)."""
    from sqlalchemy.orm import object_session

    if not (p.settings or {}).get("has_video", True):
        return None
    db = object_session(p)
    asset = db.get(MediaAsset, p.media_asset_id) if db and p.media_asset_id else None
    return str(get_storage().path(asset.storage_key)) if asset else None


def _speaker_clips_of(src: str | None, pid: str, words: list, label: str, max_clips: int = 2, max_s: float = 6.0) -> list[str]:
    if not src:
        return []
    out: list[str] = []
    for n, (a, b) in enumerate(_runs(words, label)):
        if len(out) >= max_clips or (b - a) < 1200:
            continue
        dest = get_settings().tmp_dir / f"clip_{pid}_{label}_{n}.mp4"
        try:
            ff.ffmpeg(["-ss", f"{max(0, a - 150) / 1000:.2f}", "-t", f"{min(b - a + 150, int(max_s * 1000)) / 1000:.2f}", "-i", src,
                       "-vf", "scale=-2:320,fps=6", "-c:v", "libx264", "-crf", "34", "-preset", "veryfast", "-c:a", "aac", "-ac", "1",
                       "-ar", "16000", "-b:a", "32k", str(dest)], timeout=120)
            if dest.exists() and dest.stat().st_size > 0:
                out.append(str(dest))
        except Exception as exc:  # noqa: BLE001  no picture is fine: the voice and the words still tell a lot
            log.warning("video clip skipped for %s: %s", label, exc)
    return out


def _dialogue_context(words: list, limit: int = 12000) -> str:
    """The whole script as 'speaker_0: text' lines, as transcribed: how the others address someone (names, he/she, 'sir') settles
    gender, and what they talk about shows who they are (a teacher, a student)."""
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


def _content_clips(p: Project, max_clips: int = 2, clip_s: float = 8.0) -> list[str]:
    """A couple of short, small clips (picture and sound) from the middle part of the video, so the AI can see what kind of
    production it is: a cartoon for children, a news studio, a lecture. Empty when the file has no picture."""
    return _content_clips_of(_video_src(p), p.id, p.duration_ms, max_clips, clip_s)


def _content_clips_of(src: str | None, pid: str, duration_ms: int | None, max_clips: int = 2, clip_s: float = 8.0) -> list[str]:
    if not src or not duration_ms:
        return []
    out: list[str] = []
    for n, frac in enumerate((0.2, 0.6)[:max_clips]):
        start = max(0.0, duration_ms / 1000 * frac)
        dest = get_settings().tmp_dir / f"content_{pid}_{n}.mp4"
        try:
            ff.ffmpeg(["-ss", f"{start:.2f}", "-t", f"{clip_s:.2f}", "-i", src, "-vf", "scale=-2:320,fps=4", "-c:v", "libx264", "-crf", "34",
                       "-preset", "veryfast", "-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(dest)], timeout=120)
            if dest.exists() and dest.stat().st_size > 0:
                out.append(str(dest))
        except Exception as exc:  # noqa: BLE001  the script alone still tells a lot
            log.warning("content clip skipped: %s", exc)
    return out


def describe_content(p: Project, tr, job_id: str | None = None) -> dict:
    """What the whole video is (type, audience, genre, tone) and how its voices should sound. Saved on the project and used by
    every speaker's profile and by the casting. Never raises: an unknown production only means plainer casting."""
    job = content_job(p, tr, job_id)
    return save_content(p, job()) if job else {}


def content_job(p: Project, tr, job_id: str | None = None):
    """The content profile as a call that needs no database (so it can run while other outside calls run), or None when there
    is no script to judge. Hand its answer to save_content."""
    script = _dialogue_context(tr.words, limit=16000)
    if not script.strip():
        return None
    llm = registry.get("llm")
    src = None
    try:
        src = _video_src(p)
    except Exception as exc:  # noqa: BLE001
        log.warning("content clips skipped: %s", exc)
    pid, duration_ms = p.id, p.duration_ms
    return lambda: _content_call(llm, pid, src, duration_ms, script, job_id)


def _content_call(llm, pid: str, src: str | None, duration_ms: int | None, script: str, job_id: str | None) -> dict:
    from app.connectors.base import ContentProfile

    clips: list[str] = []
    try:
        clips = _content_clips_of(src, pid, duration_ms)
    except Exception as exc:  # noqa: BLE001
        log.warning("content clips skipped: %s", exc)
    try:
        cp = run_connector(llm, "content_profile", lambda: llm.content_profile(script, clips), units=1, project_id=pid, job_id=job_id)
    except Exception as exc:  # noqa: BLE001  never stop the dub for it
        log.warning("content profile skipped: %s", exc)
        cp = ContentProfile()
    finally:
        for f in clips:
            Path(f).unlink(missing_ok=True)
    out = cp.model_dump() if isinstance(cp, ContentProfile) else {}
    if not any(out.get(k) for k in ("content_type", "audience", "voice_direction", "preferred_use_cases")):
        out = {**out, "unknown": True}
    return out


def save_content(p: Project, out: dict) -> dict:
    p.settings = {**(p.settings or {}), "content_profile": out}
    return out


def production_of(p: Project) -> dict | None:
    """The saved content profile, as the speaker profiling and casting read it (None when unknown)."""
    c = (p.settings or {}).get("content_profile") or {}
    if not c or c.get("unknown"):
        return None
    return {k: v for k, v in c.items() if k in ("content_type", "animated", "audience", "genre", "tone", "summary", "voice_direction", "avoid")
            and v not in (None, "", [])}


def describe_speaker(p: Project, tr, label: str, job_id: str | None = None) -> SpeakerProfile:
    """Gender, age group and tone of one speaker: the AI hears the voice, SEES the speaker and reads the whole conversation
    (a child's gender is hard to hear). It says how sure it is, and an unsure answer is flagged for the user to confirm."""
    return describe_speakers(p, tr, [label], job_id)[label]


def describe_speakers(p: Project, tr, labels: list[str], job_id: str | None = None) -> dict[str, SpeakerProfile]:
    """describe_speaker for several speakers at the same time. Each speaker gets exactly the same inputs as when judged alone
    (voice sample, video clips, the whole script, the production); only the waiting is shared. If the spending limit is close,
    they are judged one after another so every call is checked against the money already spent."""
    from app.connectors.base import BudgetExceeded, guard_budget, run_parallel

    labels = list(dict.fromkeys(labels))
    if not labels:
        return {}
    llm = registry.get("llm")
    script = _dialogue_context(tr.words)
    src, prod = None, None
    try:
        src = _video_src(p)
    except Exception as exc:  # noqa: BLE001  no picture: the voice and the words still tell a lot
        log.warning("video clips skipped: %s", exc)
    try:
        prod = production_of(p)
    except Exception as exc:  # noqa: BLE001
        log.warning("production unknown for the speaker profiles: %s", exc)
    workers = 4
    try:
        guard_budget(len(labels) * llm.cost_per_unit_usd, p.id)
    except BudgetExceeded:
        workers = 1
    from contextlib import nullcontext

    from sqlalchemy.orm import object_session

    from app.db.base import share_session

    db = object_session(p)
    with share_session(db) if db is not None else nullcontext():  # the call log goes through this session: no SQLite lock wait
        res = run_parallel(lambda lab: _profile_one(llm, p.id, src, tr.words, lab, script, prod, job_id, tr.events), labels, max_workers=workers)
    out: dict[str, SpeakerProfile] = {}
    for lab, (prof, err) in zip(labels, res):
        if err is not None:  # _profile_one never raises; belt and braces
            log.warning("speaker profile skipped for %s: %s", lab, err)
        out[lab] = prof if isinstance(prof, SpeakerProfile) else SpeakerProfile()
    return out


def _profile_one(llm, pid: str, src: str | None, words: list, label: str, script: str, prod: dict | None,
                 job_id: str | None, events: list | None = None) -> SpeakerProfile:
    """One speaker's profile. Works on plain values only (no database), so several can run at once."""
    sample = " ".join(w.text for w in words if w.speaker == label)[:300]
    if not sample:
        return SpeakerProfile()
    audio, clips = None, []
    try:
        audio = _voice_sample(pid, words, label, events=events)
    except Exception as exc:  # noqa: BLE001  no audio sample: the profile falls back to the words alone
        log.warning("voice sample skipped for %s: %s", label, exc)
    try:
        clips = _speaker_clips_of(src, pid, words, label)
    except Exception as exc:  # noqa: BLE001
        log.warning("video clips skipped for %s: %s", label, exc)
    context = script.replace(label + ":", f"{label} (the speaker to describe):")
    prof = SpeakerProfile()
    try:
        prof = run_connector(llm, "speaker_profile", lambda: llm.speaker_profile(audio, sample, context, clips, prod), units=1, project_id=pid,
                             job_id=job_id)
        if (prof.gender or prof.age) and not prof.confidence:
            prof.confidence = 0.6  # the AI did not say how sure it is
    except Exception as exc:  # noqa: BLE001  the profile only guides the voice choice: never stop the dub (or the casting) for it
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
                                                    "source": prof.source or "ai", "needs_confirmation": bool(unsure),
                                                    "profession": prof.profession, "voice_style": prof.voice_style,
                                                    "casting_brief": prof.casting_brief, "role": prof.role,
                                                    "source_voice": prof.source_voice}}


def check_speakers(p: Project, tr, speakers: list[Speaker]) -> None:
    """Check each speaker's profile against their own audio (free, local): too little speech, a voice that does not fit the
    gender or age, two people joined into one speaker. Warnings are kept on the profile for the user. Never raises."""
    from app.services import speaker_check

    content = vmatch.project_content(p)
    for s in speakers:
        try:
            speaker_check.apply(s, speaker_check.check(p.id, tr, s.label, s.gender, s.age, content))
        except Exception as exc:  # noqa: BLE001
            log.warning("speaker check skipped for %s: %s", s.label, exc)


def deep_casting(p: Project) -> bool:
    """Listen to every speaker and test the voice before it is chosen (paid calls; on unless the project turns it off)."""
    return bool((p.settings or {}).get("deep_casting", True))


MIN_DEEP_SPEECH_S = 6.0  # a speaker with less clear speech than this is cast the ordinary way (nothing reliable to listen to or test)


def casting_plan(p: Project, tr, todo: list[Speaker]) -> tuple[int | None, dict[str, float], set[str]]:
    """(how many speakers may be cast deeply, how much each speaks). The money the dub itself needs is kept first, so a video
    with many speakers is never left half voiced because casting spent the project's limit (services/budget_plan.py)."""
    from app.connectors.base import spend
    from app.core.config import get_settings
    from app.services import budget_plan as bp

    said: dict[str, float] = {}
    secs: dict[str, float] = {}
    chars = 0
    for w in tr.words:
        said[w.speaker] = said.get(w.speaker, 0.0) + len(w.text) + 1
        secs[w.speaker] = secs.get(w.speaker, 0.0) + max(0, w.end_ms - w.start_ms) / 1000
        chars += len(w.text) + 1
    weight = {s.id: said.get(s.label, 0.0) for s in todo}
    quiet = {s.id for s in todo if secs.get(s.label, 0.0) < MIN_DEEP_SPEECH_S}
    try:
        tts = registry.get("tts")
        lines = max(1, sum(1 for a, b in zip(tr.words, tr.words[1:]) if a.speaker != b.speaker) + 1)
        reserve = bp.dub_reserve_usd(chars, lines, getattr(tts, "cost_per_unit_usd", 0.0) or 0.0)
        room = get_settings().project_budget_usd - spend(p.id)
        k = bp.deep_speaker_count(len(todo), room, reserve)
    except Exception as exc:  # noqa: BLE001  no estimate: keep the old behaviour (every speaker deep)
        log.warning("casting budget not estimated: %s", exc)
        return None, weight, quiet
    if k < len(todo):
        log.info("deep casting for %d of %d speakers (room %.2f USD, dub reserve %.2f USD)", k, len(todo), room, reserve)
    return k, weight, quiet


def run_speakers(db: Session, c: Ctx) -> dict:
    from app.connectors.base import run_parallel

    p = db.get(Project, c.project_id)
    tr = _load_transcript(db, p.id)
    labels = sorted({w.speaker for w in tr.words}) or ["speaker_0"]
    if not tr.has_diarization:
        labels = ["speaker_0"]
        p.settings = {**(p.settings or {}), "no_diarization": True}
    existing = {s.label: s for s in db.query(Speaker).filter_by(project_id=p.id).all()}
    # the voices in the account and (the first time) what kind of video this is are read at the same time: every voice is
    # chosen to suit the video
    vp, lang = registry.get("voices"), p.dub_lang
    jobs = [lambda: vsvc.fetch_catalog(vp, lang)]
    cjob = content_job(p, tr, c.job_id) if any(lab not in existing for lab in labels) and not (p.settings or {}).get("content_profile") else None
    if cjob:
        jobs.append(cjob)
    got = run_parallel(lambda f: f(), jobs)
    if cjob:
        save_content(p, got[1][0] if got[1][1] is None else {"unknown": True})
    infos, err = got[0]
    if err is not None:
        raise err
    vsvc.store_catalog(db, infos)
    db.commit()  # the voice list is saved now: an open write lock for the whole step stops the job's heartbeat (jobs/worker.py)
    # every speaker that needs judging is judged at the same time: new ones, and any cast blind earlier (no gender or age
    # known, e.g. the AI helper was down)
    blind = [s for s in existing.values() if not s.voice_locked and not s.gender and not s.age]
    profiles = describe_speakers(p, tr, [lab for lab in labels if lab not in existing] + [s.label for s in blind], c.job_id)
    fresh: list[Speaker] = []
    for i, lab in enumerate(labels):
        if lab in existing:
            continue
        prof = profiles[lab]
        spk = Speaker(project_id=p.id, label=lab, name=f"Speaker {i + 1}", color=PALETTE[i % len(PALETTE)])
        store_profile(spk, prof)
        db.add(spk)
        db.flush()
        fresh.append(spk)
        db.add(Track(project_id=p.id, name=spk.name, type="main_character", color=spk.color, order=i))
    db.flush()
    for s in blind:
        prof = profiles[s.label]
        if prof.gender or prof.age:
            store_profile(s, prof)
    check_speakers(p, tr, fresh + blind)
    db.flush()
    # cast new speakers together, and re-cast any whose voice belongs to a service that is no longer switched on
    stale = [s for s in existing.values() if not s.voice_locked and not (s.voice_id and (v := db.get(Voice, s.voice_id)) and vsvc.usable(v))]
    again = [s for s in blind if (s.gender or s.age) and s not in stale]
    todo = fresh + stale + again
    lib = vmatch.wants_library(p) and bool(todo)
    if lib:
        vmatch.search_library(db, p, todo)  # native voices for the target language; only a voice that is really chosen is added
    deep_limit, weight, quiet = None, {}, set()
    if todo:
        deep_limit, weight, quiet = casting_plan(p, tr, todo)
    cast = vmatch.auto_assign(db, p, todo, include_library=lib, job_id=c.job_id, deep=deep_casting(p), deep_limit=deep_limit, weight=weight,
                              no_deep=quiet)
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
    # non-speech events: never silently dropped. Vocal sounds (laughs, screams...) are performed by the dub voice;
    # anything else, or a sound the project's rules say to leave, keeps the original (see services/sounds.py)
    rules = p.non_speech_rules or {}
    for e in tr.events:
        rule = sounds.rule_for(e.label, rules)
        near = min((x for x in drafts), key=lambda x: min(abs(x.start_ms - e.end_ms), abs(x.end_ms - e.start_ms)), default=None)
        spk = spk_by_label.get(near.speaker) if near else None  # the nearest speaker owns the sound, so it can get a voice
        if not spk:
            rule = "leave"  # nobody to voice it
        seg = Segment(project_id=p.id, idx=n, start_ms=e.start_ms, end_ms=max(e.end_ms, e.start_ms + 100), text=e.label,
                      speaker_id=spk.id if spk else None, track_id=track_by_spk.get(spk.id) if spk else None,
                      translation=sounds.tag_of(e.label) if rule == "dub" else "", kind="effort_non_speech",
                      status="approved", status_reason=f"non-speech: {rule}", audio_stale=False)
        db.add(seg)
        n += 1
    db.flush()
    for i, s in enumerate(db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms, Segment.end_ms)):
        s.idx = i
    return {"segments": n}


_ = (json, get_settings, transition)
