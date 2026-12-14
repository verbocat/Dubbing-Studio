"""Steps 10-12: generate voice (global bounded concurrency), fit check (audio stage), mix."""
from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import ff, mixer
from app.audio import fx as fxm
from app.connectors import registry
from app.connectors.base import PermanentError, TransientError, content_hash, run_connector
from app.core.errors import ApiError
from app.models import Project, Segment, SegmentAudio, Speaker, Track, Voice
from app.pipeline import timing
from app.pipeline.context import Ctx, put_artifact
from app.pipeline.steps_media import work
from app.services import delivery as dsvc
from app.services import qc_bridge
from app.services import tts as tsvc
from app.services import voices as vsvc
from app.services.common import pkey
from app.services.status import transition
from app.storage.local import get_storage

_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tts")  # GLOBAL cap across requests and jobs
_pool_lock = threading.Lock()
AUDIO_KINDS = ("dialogue", "background_voice", "effort_non_speech")  # a non-speech line is voiced only when it has text, e.g. "[laughs]"
HUMAN_STATES = ("translated", "in_review", "changes_requested", "needs_review", "approved", "audio_rendered")

log = logging.getLogger("pipeline")


def _segs(db: Session, pid: str) -> list[Segment]:
    return db.query(Segment).filter_by(project_id=pid).order_by(Segment.start_ms, Segment.end_ms).all()


def _eligible(p: Project, s: Segment, draft: bool) -> bool:
    if s.kind not in AUDIO_KINDS or not s.translation.strip() or s.status == "rejected":
        return False
    if s.status in ("approved", "audio_rendered"):
        return True
    if p.mode == "ai_only":
        return s.status in ("translated", "needs_review", "in_review", "changes_requested")
    return draft and s.status in ("translated", "in_review", "needs_review", "changes_requested")


def _only(c: Ctx, s: Segment) -> bool:
    ids = c.payload.get("segment_ids")
    return not ids or s.id in ids


def h_voice(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    tts = registry.get("tts")
    spk = {s.id: s.voice_id for s in db.query(Speaker).filter_by(project_id=p.id)}
    return content_hash("voice", tts.name, (p.settings or {}).get("tts_model"), p.mode, c.payload.get("segment_ids"),
                        [(s.id, s.translation, s.audio_stale, s.active_audio_id, s.status, s.voice_override_id, spk.get(s.speaker_id),
                          s.speed, s.delivery) for s in _segs(db, p.id)])


def _keep_original_sounds(db: Session, p: Project, c: Ctx) -> int:
    """Non-speech sounds with the 'leave' rule (laughs, gasps...) keep the ORIGINAL sound: the mix only holds the
    background stem, so without this the sound would vanish from the dub."""
    st = get_storage()
    wanted = [s for s in _segs(db, p.id) if s.kind == "effort_non_speech" and not (s.translation or "").strip()
              and not s.active_audio_id and s.status != "rejected" and _only(c, s)]
    vocals = st.path(work(p.id, "sep/vocals.wav"))
    if not wanted or not vocals.exists():
        return 0
    n = 0
    for s in wanted:
        clip = ff.read_slice(vocals, s.start_ms, s.end_ms)
        if len(clip) < ff.SR // 20:
            continue
        clip = ff.fade_edges(clip, 20)
        aid = uuid.uuid4().hex[:16]
        key = pkey(p.id, "seg", s.id, f"{aid}.wav")
        ff.write_wav(st.ensure_parent(key), clip)
        db.add(SegmentAudio(id=aid, segment_id=s.id, storage_key=key, source="original", duration_ms=int(len(clip) * 1000 / ff.SR),
                            provider="original", meta={"kept_from": "vocals"}))
        s.active_audio_id, s.audio_stale = aid, False
        n += 1
    db.commit()
    return n


def run_voice(db: Session, c: Ctx, draft: bool = False) -> dict:
    p = db.get(Project, c.project_id)
    spks = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    todo = []
    tts_name = registry.get("tts").name
    for s in _segs(db, p.id):
        if not _eligible(p, s, draft) or not _only(c, s):
            continue
        cur = db.get(SegmentAudio, s.active_audio_id) if s.active_audio_id else None
        if cur and cur.source == "uploaded" and not (s.fit or {}).get("force_tts"):
            continue
        if cur and not s.audio_stale and cur.provider == tts_name:
            continue
        v = tsvc.voice_for(db, s, spks.get(s.speaker_id))
        if not v:
            s.status, s.status_reason = "needs_review", "no voice assigned. Pick one in Speakers."
            continue
        if not vsvc.usable(v):
            s.status, s.status_reason = "needs_review", f"voice '{v.name}' belongs to another service ({v.provider}). Pick a voice in Speakers."
            continue
        todo.append((s, v))
    kept = _keep_original_sounds(db, p, c)
    generated = failed = 0
    jobs = []
    for s, v in todo:
        vsvc.ensure_in_account(db, v)
    db.commit()  # release the write lock before worker threads log their own connector calls
    delivery_cache = {s.id: tsvc.delivery_for(s) for s, _ in todo}
    for s, v in todo:
        d = delivery_cache[s.id]
        rate = max(0.7, min(1.25, s.speed or 1.0))
        jobs.append((s, v, _POOL.submit(tsvc.synth, p, s.translation, v, d, rate, job_id=c.job_id)))
    for i, (s, v, f) in enumerate(jobs):
        c.check()
        try:
            res = f.result()
        except (PermanentError, ApiError) as e:
            s.status, s.status_reason, failed = "needs_review", f"voice generation failed: {str(e)[:120]}", failed + 1
            db.commit()
            continue
        except Exception as e:  # noqa: BLE001  one failing segment never fails the job
            s.status, s.status_reason, failed = "needs_review", f"voice generation failed: {type(e).__name__}", failed + 1
            continue
        a = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name)
        s.active_audio_id, s.audio_stale = a.id, False
        s.fit = {**(s.fit or {}), "measured_ms": a.duration_ms, "final_ms": a.duration_ms, "rate": res.applied_rate, "tempo": 1.0, "force_tts": False}
        tsvc.calibrate(v, s.translation, a.duration_ms)
        if s.status == "needs_review" and (s.status_reason or "").startswith(("voice generation failed", "no voice assigned", "voice '")):
            s.status, s.status_reason = "approved", ""  # the problem that blocked this line is gone
        if p.mode == "ai_only" and s.status in ("in_review", "translated"):
            s.status, s.status_reason = "approved", ""  # AI only has no review step: a line with fresh voice is simply done
        if s.status == "approved":
            s.approved_revision = s.revision  # the approval covers the text this voice was just made from
            transition(s, "audio_rendered", "system")
        generated += 1
        db.commit()  # short write transactions: worker threads log their connector calls concurrently
        c.progress((i + 1) / max(len(jobs), 1), "Generating voices")
    return {"generated": generated, "failed": failed, "kept_original": kept}


def _next_gap(segs: list[Segment], k: int, duration_ms: int = 0) -> int:
    """Silence available after line k before the next line of the same speaker (or the end of the video)."""
    s = segs[k]
    nxt = [x for x in segs[k + 1:] if x.speaker_id == s.speaker_id and x.kind in AUDIO_KINDS]
    if nxt:
        return max(0, nxt[0].start_ms - s.end_ms - 10)
    return max(0, (duration_ms - s.end_ms) if duration_ms else 10_000)


def h_fit_audio(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    return content_hash("fit_audio", c.payload.get("segment_ids"),
                        [(s.id, s.translation, s.active_audio_id, s.audio_stale, s.status, s.start_ms, s.end_ms) for s in _segs(db, p.id)])


def run_fit_audio(db: Session, c: Ctx, draft: bool = False) -> dict:
    p = db.get(Project, c.project_id)
    llm = registry.get("llm")
    spks = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    segs = _segs(db, p.id)
    st = get_storage()
    stats = {"ok": 0, "rate": 0, "tempo": 0, "borrow": 0, "shorten": 0, "review": 0}
    for k, s in enumerate(segs):
        c.check()
        if s.kind != "dialogue" or not s.active_audio_id or s.audio_stale or not _only(c, s):
            continue
        v = tsvc.voice_for(db, s, spks.get(s.speaker_id))
        caps = registry.get("tts").voice_caps(v.provider_voice_id, (p.settings or {}).get("tts_model", "")) if v else None
        fit = dict(s.fit or {})
        shortens, rate_done, tempo_done = int(fit.get("shortens", 0)), False, False
        if fit.get("fitted_audio") == s.active_audio_id:
            continue  # already fitted: never compound tempo or rate on a re-run
        fit["tempo"], fit["rate"] = 1.0, 1.0
        fit.pop("extend_ms", None)
        for _ in range(8):
            a = db.get(SegmentAudio, s.active_audio_id)
            measured = a.duration_ms
            gap = _next_gap(segs, k, p.duration_ms)
            dec = timing.decide(measured, s.dur_ms, gap, supports_rate=bool(caps and caps.supports_rate) and a.source == "tts",
                                rate_done=rate_done, tempo_done=tempo_done, allow_borrow=True,
                                shortens_left=(3 - shortens) if a.source == "tts" else 0)
            fit.update({"measured_ms": measured, "final_ms": measured, "overrun_ms": max(0, measured - s.dur_ms)})
            if dec.action == "ok":
                stats["ok"] += 1
                break
            if dec.action == "rate":
                rate_done = True
                if v:
                    res = tsvc.synth(p, s.translation, v, tsvc.delivery_for(s), dec.rate, job_id=c.job_id)
                    na = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name, label="rate fit")
                    s.active_audio_id = na.id
                    fit["rate"] = res.applied_rate
                    stats["rate"] += 1
                continue
            if dec.action == "tempo":
                tempo_done = True
                if v and dec.tempo > 1.001:
                    x = ff.read_wav(st.path(a.storage_key))
                    import uuid

                    from app.models import Take

                    y = ff.fade_edges(ff.tempo(x, dec.tempo), 8)
                    aid = uuid.uuid4().hex[:16]
                    key = pkey(p.id, "seg", s.id, f"{aid}.wav")
                    path = st.ensure_parent(key)
                    ff.write_wav(path, y)
                    side = Path(str(st.path(a.storage_key)) + ".txt")
                    if side.exists():
                        Path(str(path) + ".txt").write_text(side.read_text(encoding="utf-8"), encoding="utf-8")
                    na = SegmentAudio(id=aid, segment_id=s.id, storage_key=key, source=a.source, duration_ms=int(len(y) * 1000 / 48000),
                                      text_hash=a.text_hash, voice_id=a.voice_id, provider=a.provider, meta={**a.meta, "tempo": dec.tempo})
                    db.add(na)
                    db.add(Take(segment_id=s.id, audio_id=aid, label="tempo fit"))
                    s.active_audio_id = na.id
                    fit["tempo"] = round(fit.get("tempo", 1.0) * dec.tempo, 3)
                    stats["tempo"] += 1
                continue
            if dec.action == "borrow":
                fit["extend_ms"] = dec.borrow_ms
                stats["borrow"] += 1
                break
            if dec.action == "shorten" and v and a.source == "tts":
                cps = tsvc.cps_for(v, p.dub_lang)
                try:
                    opts = run_connector(llm, "shorten", lambda: llm.shorten(s.translation, timing.budget_chars(s.dur_ms, cps), p.dub_lang, "shorten",
                                                                             spks[s.speaker_id].notes if s.speaker_id in spks else "", None, p.glossary, 1),
                                         units=1, project_id=p.id, job_id=c.job_id)
                except (PermanentError, TransientError, ValueError) as exc:
                    log.warning("shortening skipped: %s: %s", type(exc).__name__, str(exc)[:160])
                    opts = []
                shortens += 1
                fit["shortens"] = shortens
                if opts and opts[0].strip() and len(opts[0]) < len(s.translation):
                    s.translation = opts[0]
                    s.revision += 1
                    res = tsvc.synth(p, s.translation, v, tsvc.delivery_for(s), 1.0, job_id=c.job_id)
                    na = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name, label="shortened")
                    s.active_audio_id = na.id
                    rate_done = tempo_done = False
                    fit["tempo"], fit["rate"] = 1.0, 1.0
                    stats["shorten"] += 1
                    continue
                shortens = 3
                continue
            s.status, s.status_reason = "needs_review", f"voice is {max(0, measured - s.dur_ms)} ms too long for its slot"
            fit["overrun_ms"] = max(0, measured - s.dur_ms)
            stats["review"] += 1
            break
        else:
            s.status, s.status_reason = "needs_review", "could not fit the line into its slot"
            stats["review"] += 1
        fit["fitted_audio"] = s.active_audio_id
        s.fit = fit
    # premix QC (dialogue only): local checks every time
    qc_bridge.run_stage(db, p, "premix", None, {})
    return stats


def h_mix(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    segs = _segs(db, p.id)
    tr = [(t.id, t.gain_db, t.pan, t.mute, t.solo, t.ducks_background) for t in db.query(Track).filter_by(project_id=p.id)]
    from app.pipeline.context import get_artifact

    bg = get_artifact(db, p.id, "background")
    return content_hash("mix", bg.hash if bg else "", p.duration_ms, [(s.id, s.active_audio_id, s.start_ms, s.gain_db, fxm.key(s.fx), s.track_id, s.cut_off_ms) for s in segs], tr, (p.settings or {}).get("mix"), (p.settings or {}).get("qc_profile"))


def build_clips(db: Session, p: Project) -> list[mixer.ClipSpec]:
    st = get_storage()
    tracks = db.query(Track).filter_by(project_id=p.id).order_by(Track.order).all()
    default_track = next((t.id for t in tracks if t.type == "main_character"), tracks[0].id if tracks else "")
    clips = []
    for s in _segs(db, p.id):
        if s.kind not in AUDIO_KINDS or not s.active_audio_id or s.status == "rejected":
            continue
        a = db.get(SegmentAudio, s.active_audio_id)
        if not a or not st.exists(a.storage_key):
            continue
        path = st.path(a.storage_key)
        tweaks = fxm.clean(s.fx)
        if tweaks:  # pitch / tempo / tone tweaks: the same copy the editor played
            fkey = pkey(p.id, "work", f"fx/{s.id}_{a.id}_{fxm.key(tweaks)}.wav")
            try:
                if not st.exists(fkey):
                    fxm.render(path, st.ensure_parent(fkey), tweaks)
                path = st.path(fkey)
            except Exception as exc:  # noqa: BLE001  a failed tweak never blocks the mix: the untouched take is used
                log.warning("voice tweaks skipped for %s: %s", s.id, exc)
        clips.append(mixer.ClipSpec(track_id=s.track_id or default_track, start_ms=s.start_ms, path=str(path),
                                    gain_db=s.gain_db, fade_out_ms=max(s.cut_off_ms or 0, s.fade_out_ms or 0), fade_in_ms=s.fade_in_ms or 0, seg_id=s.id))
    return clips


def run_mix(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    st = get_storage()
    tracks = [mixer.TrackSpec(t.id, t.gain_db, t.pan, t.mute, t.solo, t.ducks_background) for t in db.query(Track).filter_by(project_id=p.id)]
    mo = (p.settings or {}).get("mix", {})
    opt = mixer.MixOptions(duck_db=float(mo.get("duck_db", 12)), profile=(p.settings or {}).get("qc_profile", "web"),
                           custom_profile=(p.settings or {}).get("custom_profile"), bed_gain_db=float(mo.get("bed_gain_db", 0)))
    out_dir = str(st.path(pkey(p.id, "mix")))
    bg = str(st.path(work(p.id, "sep/background.wav")))
    c.progress(0.05, "Mixing", force=True)
    res = mixer.render(p.duration_ms, tracks, build_clips(db, p), bg, out_dir, opt, lambda f: c.progress(f, "Mixing"))
    info = {"mix": res.mix, "dialogue": res.dialogue, "bed": res.bed, "me_bed": res.me_bed, "stems": res.stems,
            "gain_db": res.gain_db, "measured": res.measured, "final": res.final, "samples": res.length_samples}
    put_artifact(db, p.id, "mix", "mix", pkey(p.id, "mix", "mix.wav"), c.chain, info)
    return {"gain_db": round(res.gain_db, 2), "lufs": round(res.final.get("lufs", 0), 2)}


_ = (dsvc, Voice, vsvc, _pool_lock)
