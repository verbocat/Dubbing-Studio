"""Steps 10-12: generate voice (global bounded concurrency), fit check (audio stage), mix."""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import blend, ff, mixer, scene_mix, stem_clean
from app.audio import fx as fxm
from app.connectors import registry
from app.connectors.base import BudgetExceeded, PermanentError, content_hash
from app.core.errors import ApiError
from app.core.text import strip_tags
from app.models import Project, Segment, SegmentAudio, Speaker, Track, Voice
from app.pipeline import timing
from app.pipeline.context import Ctx, put_artifact
from app.pipeline.steps_media import work
from app.services import delivery as dsvc
from app.services import qc_bridge
from app.services import sounds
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
                          s.speed, s.delivery) for s in _segs(db, p.id)],
                        sorted(s.id for s in _segs(db, p.id) if sounds.auto_upgradable(s, p.non_speech_rules)))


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


def _upgrade_sounds(db: Session, p: Project) -> int:
    """Projects made before sounds were dubbed kept the ORIGINAL actor's laugh next to AI dialogue. Sound lines that
    nobody chose to keep become dubbed lines (the original stays playing until the new take exists)."""
    n = 0
    for s in _segs(db, p.id):
        if sounds.auto_upgradable(s, p.non_speech_rules):
            s.translation, s.status_reason, s.audio_stale = sounds.tag_of(s.text) or s.text, "non-speech: dub", True
            n += 1
    if n:
        db.commit()
    return n


def _sound_companions(db: Session, c: Ctx) -> set[str]:
    """Regenerating some of a speaker's lines also re-voices that speaker's dubbed sounds that are out of date (or
    still the original), so a laugh follows a new voice."""
    ids = set(c.payload.get("segment_ids") or [])
    if not ids:
        return set()
    segs = _segs(db, c.project_id)
    spk = {s.speaker_id for s in segs if s.id in ids and s.speaker_id}
    out = set()
    for s in segs:
        if s.kind == "effort_non_speech" and s.speaker_id in spk and (s.translation or "").strip():
            cur = db.get(SegmentAudio, s.active_audio_id) if s.active_audio_id else None
            if s.audio_stale or not cur or cur.source == "original":
                out.add(s.id)
    return out


def run_voice(db: Session, c: Ctx, draft: bool = False) -> dict:
    p = db.get(Project, c.project_id)
    spks = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    todo = []
    tts_name = registry.get("tts").name
    upgraded = _upgrade_sounds(db, p)
    extra = _sound_companions(db, c)
    for s in _segs(db, p.id):
        if not _eligible(p, s, draft) or not (_only(c, s) or s.id in extra):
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
        rate = tsvc.auto_pace(s, v, p.dub_lang) if _lip_sync_on(p) else max(0.7, min(1.25, s.speed or 1.0))
        text = sounds.tts_text(s.translation, s.dur_ms) if s.kind == "effort_non_speech" else _spoken(p, s)
        jobs.append((s, v, _POOL.submit(tsvc.synth, p, text, v, d, rate, job_id=c.job_id)))
    segs_now = _segs(db, p.id)
    budget_msg = ""
    retry: list[tuple[Segment, Voice]] = []
    for i, (s, v, f) in enumerate(jobs):
        c.check()
        if budget_msg:  # the spending limit stopped the run: the lines not made yet stay as they were, so a retry makes them
            f.cancel()
            continue
        try:
            res = f.result()
        except BudgetExceeded as e:
            budget_msg = str(e)
            for _, _, g in jobs[i + 1:]:
                g.cancel()
            continue
        except (PermanentError, ApiError) as e:
            s.status, s.status_reason, failed = "needs_review", f"voice generation failed: {str(e)[:120]}", failed + 1
            retry.append((s, v))
            db.commit()
            continue
        except Exception as e:  # noqa: BLE001  one failing segment never fails the job
            s.status, s.status_reason, failed = "needs_review", f"voice generation failed: {type(e).__name__}", failed + 1
            retry.append((s, v))
            continue
        _keep_voice(db, p, s, v, res, segs_now)
        generated += 1
        db.commit()  # short write transactions: worker threads log their connector calls concurrently
        c.progress((i + 1) / max(len(jobs), 1), "Generating voices")
    # a line that failed once (a busy service, a timeout) gets one more try; a spending stop is never retried here
    for s, v in ([] if budget_msg else retry):
        c.check()
        try:
            d = delivery_cache.get(s.id) or tsvc.delivery_for(s)
            rate = tsvc.auto_pace(s, v, p.dub_lang) if _lip_sync_on(p) else max(0.7, min(1.25, s.speed or 1.0))
            text = sounds.tts_text(s.translation, s.dur_ms) if s.kind == "effort_non_speech" else _spoken(p, s)
            res = tsvc.synth(p, text, v, d, rate, job_id=c.job_id)
        except BudgetExceeded as e:
            budget_msg = str(e)
            break
        except Exception as e:  # noqa: BLE001
            log.warning("voice retry failed for %s: %s", s.id, e)
            continue
        _keep_voice(db, p, s, v, res, segs_now)
        failed, generated = failed - 1, generated + 1
        db.commit()
    if budget_msg:
        db.commit()
        raise BudgetExceeded(f"{budget_msg} {generated} lines have a voice so far; the rest are waiting. Raise the limit and press Retry: "
                             "only the missing lines are made.")
    if failed and not c.payload.get("only_steps") and (failed >= len(jobs) or failed > max(3, 0.2 * len(jobs))):
        db.commit()  # most of the dub has no voice: say so now instead of finishing a mostly silent video
        raise PermanentError(f"{failed} of {len(jobs)} lines could not get a voice. Press Retry to make them again.")
    return {"generated": generated, "failed": failed, "kept_original": kept, "sounds_to_dub": upgraded}


def _keep_voice(db: Session, p: Project, s: Segment, v: Voice, res, segs_now: list[Segment]) -> SegmentAudio:
    """Store one made voice line on its segment (shared by the first pass and the retry)."""
    a = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name)
    if s.kind == "effort_non_speech":  # a sound never runs over the next line: cut at its slot plus the free gap
        try:
            k = next(i for i, x in enumerate(segs_now) if x.id == s.id)
            cut = sounds.fit_clip(get_storage().path(a.storage_key), s.dur_ms, _next_gap(segs_now, k, p.duration_ms))
            if cut:
                a.duration_ms = cut
        except Exception as exc:  # noqa: BLE001  an uncut sound is still better than none
            log.warning("sound fit skipped for %s: %s", s.id, exc)
    s.active_audio_id, s.audio_stale = a.id, False
    s.fit = {**(s.fit or {}), "measured_ms": a.duration_ms, "final_ms": a.duration_ms, "rate": res.applied_rate, "tempo": 1.0, "force_tts": False}
    tsvc.calibrate(v, s.translation, a.duration_ms, p.dub_lang, res.applied_rate or 1.0)
    if s.status == "needs_review" and (s.status_reason or "").startswith(("voice generation failed", "no voice assigned", "voice '")):
        s.status, s.status_reason = "approved", ""  # the problem that blocked this line is gone
    if p.mode == "ai_only" and s.status in ("in_review", "translated"):
        s.status, s.status_reason = "approved", ""  # AI only has no review step: a line with fresh voice is simply done
    if s.status == "approved":
        s.approved_revision = s.revision  # the approval covers the text this voice was just made from
        transition(s, "audio_rendered", "system")
    return a


def _next_gap(segs: list[Segment], k: int, duration_ms: int = 0) -> int:
    """Silence available after line k before the next line of the same speaker (or the end of the video)."""
    s = segs[k]
    nxt = [x for x in segs[k + 1:] if x.speaker_id == s.speaker_id and x.kind in AUDIO_KINDS]
    if nxt:
        return max(0, nxt[0].start_ms - s.end_ms - 10)
    return max(0, (duration_ms - s.end_ms) if duration_ms else 10_000)


LIP_SYNC = "lip3"  # bump to re-place every line once (free, local) after a change to app/audio/phrase_align.py
MAX_LATE_MS = 450  # a dub may run on past the original by at most this much (the 0.5 s sync goal); more: shorten or flag


def _spoken(p: Project, s: Segment) -> str:
    """What the voice is asked to say: the line plus pause marks where the actor pauses (lip sync on only)."""
    if not _lip_sync_on(p):
        return s.translation
    from app.services.pauses import spoken_text

    return spoken_text(s, p.source_lang, p.dub_lang)


def _lip_sync_on(p: Project) -> bool:
    """Phrase placement is on unless the project turns it off (settings.lip_sync = false)."""
    return (p.settings or {}).get("lip_sync", True) is not False


def _lip_sync(db: Session, p: Project, s: Segment, fit: dict) -> bool:
    """Place the parts of the dub clip where the original's phrases start (see app/audio/phrase_align.py). The new
    clip is a new take, so the line can be switched back. Only voice-service clips that fit their slot are touched."""
    from app.audio import phrase_align
    from app.models import Take

    a = db.get(SegmentAudio, s.active_audio_id) if s.active_audio_id else None
    if not a or a.source != "tts" or not s.words:
        return False
    done = (a.meta or {}).get("lip_sync")
    if done:
        if isinstance(done, dict) and done.get("v") == LIP_SYNC:
            return False
        # placed by an older version: start again from the clip it was made from, so slow-downs never add up
        base = db.get(SegmentAudio, (a.meta or {}).get("lip_sync_from") or "")
        if base is None:
            base = (db.query(SegmentAudio).filter(SegmentAudio.segment_id == s.id, SegmentAudio.text_hash == a.text_hash,
                                                  SegmentAudio.id != a.id).order_by(SegmentAudio.created_at.desc()).first())
        if base is None or (base.meta or {}).get("lip_sync"):
            return False
        a = base
    room = s.dur_ms + int(fit.get("extend_ms") or 0)
    if a.duration_ms > room:
        return False  # still too long: the fit ladder above has flagged it; moving parts would only make it worse
    st = get_storage()
    try:
        x = ff.read_wav(st.path(a.storage_key))
        native = float((a.meta or {}).get("rate") or 1.0)  # a voice already asked to speak slower is slowed less here
        y, info = phrase_align.align(x, s.words, s.start_ms, room, ff.tempo, min_tempo=0.8 / min(native, 1.0))
    except Exception as exc:  # noqa: BLE001  placement is an improvement, never a reason to fail the dub
        log.warning("lip-sync placement skipped for line %s: %s: %s", s.id, type(exc).__name__, str(exc)[:160])
        return False
    info["v"] = LIP_SYNC
    fit["lip_sync"] = info
    if y is None or len(y) * 1000 // 48000 > room:
        if s.active_audio_id != a.id:  # the older placement is replaced by its plain clip, which already fits better
            s.active_audio_id = a.id
            fit["final_ms"] = a.duration_ms
            return True
        return False
    aid = uuid.uuid4().hex[:16]
    key = pkey(p.id, "seg", s.id, f"{aid}.wav")
    path = st.ensure_parent(key)
    ff.write_wav(path, y)
    side = Path(str(st.path(a.storage_key)) + ".txt")
    if side.exists():
        Path(str(path) + ".txt").write_text(side.read_text(encoding="utf-8"), encoding="utf-8")
    na = SegmentAudio(id=aid, segment_id=s.id, storage_key=key, source=a.source, duration_ms=int(len(y) * 1000 / 48000),
                      text_hash=a.text_hash, voice_id=a.voice_id, provider=a.provider, meta={**(a.meta or {}), "lip_sync": info, "lip_sync_from": a.id})
    db.add(na)
    db.add(Take(segment_id=s.id, audio_id=aid, label="lip sync"))
    s.active_audio_id = na.id
    fit["final_ms"] = na.duration_ms
    return True


def h_fit_audio(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    return content_hash("fit_audio", c.payload.get("segment_ids"), *([LIP_SYNC] if _lip_sync_on(p) else []),
                        [(s.id, s.translation, s.active_audio_id, s.audio_stale, s.status, s.start_ms, s.end_ms) for s in _segs(db, p.id)])


EARLY_MS = 500  # a dub that still ends this much before the actor's mouth stops is made fuller (once per line)


def _lengthen(db: Session, p: Project, s: Segment, v, fit: dict, segs: list[Segment], llm, spks: dict, c: Ctx, stats: dict) -> bool:
    """When the dub still stops clearly before the actor does after pace and phrase placement, the translation was
    too compressed (13 syllables for 17 of speech): one fuller, still faithful line and a new take. Once per line
    text; a person's own Speed setting or a locked line is never touched."""
    from app.pipeline.steps_text import longer_line

    ls = fit.get("lip_sync") if isinstance(fit.get("lip_sync"), dict) else {}
    gap = ls.get("end_gap_ms")
    if (not v or gap is None or gap >= -EARLY_MS or fit.get("lengthened") or fit.get("person_text") or (s.speed or 1.0) != 1.0 or s.locked
            or s.kind != "dialogue" or not s.text):
        return False
    a = db.get(SegmentAudio, (db.get(SegmentAudio, s.active_audio_id).meta or {}).get("lip_sync_from") or s.active_audio_id)
    if not a or a.source != "tts":
        return False
    fit["lengthened"] = True  # one try, whatever happens
    cur = len(strip_tags(s.translation or ""))
    at1 = max(1, int(a.duration_ms * float((a.meta or {}).get("rate") or 1.0)))  # this text at normal pace
    target = int(cur * tsvc.speech_end_ms(s) * 0.95 / at1)
    most = int(cur * s.dur_ms * tsvc.PACE_MAX / at1)
    new = longer_line(p, s, segs, llm, target, most, spks[s.speaker_id].notes if s.speaker_id in spks else "", c.job_id)
    if not new or new == s.translation:
        return False
    fit["lengthened_from"] = s.translation
    s.translation = new
    s.revision += 1
    res = tsvc.synth(p, _spoken(p, s), v, tsvc.delivery_for(s), tsvc.auto_pace(s, v, p.dub_lang), job_id=c.job_id)
    na = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name, label="fuller line")
    s.active_audio_id = na.id
    fit.pop("lip_sync", None)
    stats["lengthen"] = stats.get("lengthen", 0) + 1
    return True


def _resync(db: Session, p: Project, s: Segment, v, fit: dict, segs: list[Segment], llm, spks: dict, c: Ctx, stats: dict) -> bool:
    """An already fitted line that placement could not bring within 0.5 s: once, a fuller line (dub ends far too
    early), else a new take with pause marks where the actor pauses (when the take was made without them). True
    when a new take was made, so the fit ladder runs again on it."""
    ls = fit.get("lip_sync") if isinstance(fit.get("lip_sync"), dict) else {}
    if ls.get("in_sync") is not False or not v or s.locked:
        return False
    if _lengthen(db, p, s, v, fit, segs, llm, spks, c, stats):
        return True
    if fit.get("paused"):
        return False
    a = db.get(SegmentAudio, s.active_audio_id)
    base = db.get(SegmentAudio, (a.meta or {}).get("lip_sync_from") or a.id) if a else None
    if not base or base.source != "tts":
        return False
    want = _spoken(p, s)
    from app.services.pauses import MARK

    if want.count(MARK) <= str((base.meta or {}).get("sent_text") or "").count(MARK):
        return False  # nothing the voice was not already asked for
    fit["paused"] = True
    rate = float((base.meta or {}).get("rate") or 1.0)
    res = tsvc.synth(p, want, v, tsvc.delivery_for(s), rate, job_id=c.job_id)
    na = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name, label="actor's pauses")
    s.active_audio_id = na.id
    fit.pop("lip_sync", None)
    stats["paused"] = stats.get("paused", 0) + 1
    return True


def run_fit_audio(db: Session, c: Ctx, draft: bool = False) -> dict:
    p = db.get(Project, c.project_id)
    llm = registry.get("llm")
    spks = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    segs = _segs(db, p.id)
    st = get_storage()
    stats = {"ok": 0, "rate": 0, "tempo": 0, "borrow": 0, "shorten": 0, "review": 0, "lip_sync": 0, "pace": 0, "retake": 0}
    lips = _lip_sync_on(p)
    for k, s in enumerate(segs):
        c.check()
        if s.kind != "dialogue" or not s.active_audio_id or s.audio_stale or not _only(c, s):
            continue
        v = tsvc.voice_for(db, s, spks.get(s.speaker_id))
        caps = registry.get("tts").voice_caps(v.provider_voice_id, (p.settings or {}).get("tts_model", "")) if v else None
        fit = dict(s.fit or {})
        shortens, rate_done, tempo_done = int(fit.get("shortens", 0)), False, False
        if fit.get("fitted_audio") == s.active_audio_id:
            # already fitted: never compound tempo or rate on a re-run. A line fitted before phrase placement existed
            # gets only that (free, no new voice), once.
            old = fit.get("lip_sync")
            if lips and not (isinstance(old, dict) and old.get("v") == LIP_SYNC):
                if _lip_sync(db, p, s, fit):
                    fit["fitted_audio"] = s.active_audio_id
                    stats["lip_sync"] += 1
                if not (isinstance(fit.get("lip_sync"), dict) and fit["lip_sync"].get("v") == LIP_SYNC):
                    fit["lip_sync"] = {"mode": "none", "v": LIP_SYNC}
                # still out of sync after placement: a fuller line, or a take that pauses where the actor pauses (once)
                if not _resync(db, p, s, v, fit, segs, llm, spks, c, stats):
                    s.fit = fit
                    continue
            else:
                s.fit = fit
                continue
        for attempt in range(2):  # a second round only after the line was made fuller (see _lengthen)
            cur0 = db.get(SegmentAudio, s.active_audio_id)
            fit["tempo"], fit["rate"] = 1.0, float(((cur0.meta or {}) if cur0 else {}).get("rate") or 1.0)
            fit.pop("extend_ms", None)
            pace_done = not lips or (s.speed or 1.0) != 1.0  # a pace a person set is never changed
            retake_done = False
            for _ in range(8):
                a = db.get(SegmentAudio, s.active_audio_id)
                measured = a.duration_ms
                if lips and not retake_done and v and a.source == "tts":
                    # a take several times longer than this voice ever needs for the text is a glitch of the voice
                    # service (long silence, extra sounds): one new take, at a hair different speed so it is not the
                    # same cached clip again
                    retake_done = True
                    now = float((a.meta or {}).get("rate") or 1.0)
                    pred = tsvc.predict_ms(v, s.translation, p.dub_lang, now)
                    if pred and measured > max(2.5 * pred, pred + 1500):
                        res = tsvc.synth(p, _spoken(p, s), v, tsvc.delivery_for(s), round(now * 1.01, 3), job_id=c.job_id)
                        na = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name, label="new take")
                        s.active_audio_id = na.id
                        stats["retake"] += 1
                        continue
                gap = _next_gap(segs, k, p.duration_ms)
                dec = timing.decide(measured, s.dur_ms, min(gap, MAX_LATE_MS), supports_rate=bool(caps and caps.supports_rate) and a.source == "tts",
                                    rate_done=rate_done, tempo_done=tempo_done, allow_borrow=True,
                                    shortens_left=(3 - shortens) if a.source == "tts" else 0)
                fit.update({"measured_ms": measured, "final_ms": measured, "overrun_ms": max(0, measured - s.dur_ms)})
                if dec.action == "ok":
                    if not pace_done and v and a.source == "tts" and caps and caps.supports_rate:
                        # the clip fits but may end clearly before the original speech: ask the voice for the pace that
                        # makes it end with the original (worked out from this real clip, so it is right for this take)
                        pace_done = True
                        now = float((a.meta or {}).get("rate") or 1.0)
                        target = tsvc.speech_end_ms(s)
                        want = tsvc.pace_to_fit(int(measured * now), target)
                        if target - measured > 400 and want < now - 0.03:
                            res = tsvc.synth(p, _spoken(p, s), v, tsvc.delivery_for(s), want, job_id=c.job_id)
                            na = tsvc.store_clip(db, p, s, res, v, text=s.translation, provider=registry.get("tts").name, label="pace fit")
                            s.active_audio_id = na.id
                            fit["rate"] = res.applied_rate
                            stats["pace"] += 1
                            continue
                    stats["ok"] += 1
                    break
                if dec.action == "rate":
                    rate_done = True
                    if v:
                        now = float((a.meta or {}).get("rate") or 1.0)  # the clip may already have a pace of its own
                        res = tsvc.synth(p, _spoken(p, s), v, tsvc.delivery_for(s), min(timing.TEMPO_TTS_CAP, round(now * dec.rate, 3)), job_id=c.job_id)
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
                    from app.pipeline.steps_text import shorter_line

                    cur = len(strip_tags(s.translation or ""))
                    # what this voice really fits in the slot at a light speed-up, from the clip just measured at normal speed
                    budget = max(1, int(cur * s.dur_ms * timing.TEMPO_FX_CAP / max(measured * fit.get("rate", 1.0) * fit.get("tempo", 1.0), 1)))
                    new = shorter_line(p, s, segs, llm, budget, spks[s.speaker_id].notes if s.speaker_id in spks else "", c.job_id)
                    shortens += 1
                    fit["shortens"] = shortens
                    if new:
                        fit.setdefault("shortened_from", s.translation)
                        s.translation = new
                        s.revision += 1
                        res = tsvc.synth(p, _spoken(p, s), v, tsvc.delivery_for(s), 1.0, job_id=c.job_id)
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
            fit.pop("lip_sync", None)
            if lips and _lip_sync(db, p, s, fit):
                stats["lip_sync"] += 1
            if attempt or not lips or not _lengthen(db, p, s, v, fit, segs, llm, spks, c, stats):
                break
        if lips and not isinstance(fit.get("lip_sync"), dict):
            fit["lip_sync"] = {"mode": "none", "v": LIP_SYNC}  # nothing to place (clip at or over its slot): not tried again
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
    return content_hash("mix", bg.hash if bg else "", _bg_clean_version(p), blend.VERSION if blend_mode(p) != "off" else 0, p.duration_ms, [(s.id, s.active_audio_id, s.start_ms, s.gain_db, fxm.key(s.fx), s.track_id, s.cut_off_ms) for s in segs], tr, (p.settings or {}).get("mix"), (p.settings or {}).get("qc_profile"))


def _bg_clean_version(p: Project) -> int:
    """0 when the user switched the background clean-up off (project settings mix.bg_clean = false)."""
    return stem_clean.VERSION if ((p.settings or {}).get("mix") or {}).get("bg_clean", True) else 0


def clean_background_key(pid: str, regions: list[tuple[int, int]] | None = None) -> str:
    """The cleaned background's file. With dub lines it depends on where they are, so their times are in the name."""
    tag = f"_{content_hash('bg_lines', regions)[:10]}" if regions else ""
    return work(pid, f"sep/background_clean_v{stem_clean.VERSION}{tag}.wav")


def _forget_old_backgrounds(folder: Path, keep: Path) -> None:
    """Older cleaned copies (other line times, older versions) are a cache: keep only the one in use."""
    for f in folder.glob("background_clean_v*.wav"):
        try:
            if f != keep:
                f.unlink()
        except OSError:
            pass


def background_for_mix(p: Project, progress=None, regions: list[tuple[int, int]] | None = None) -> str:
    """The background the mix uses: the cleaned copy (built once, rebuilt when the separation or the dub lines'
    times change), or the raw separated background when the clean-up is off or fails. `regions`: where dub lines
    play (ms); the original voice is removed more firmly there. A failed clean-up never blocks the mix."""
    st = get_storage()
    raw = st.path(work(p.id, "sep/background.wav"))
    if not _bg_clean_version(p) or not raw.exists():
        return str(raw)
    key = clean_background_key(p.id, regions)
    out = st.path(key)
    try:
        if out.exists() and out.stat().st_mtime >= raw.stat().st_mtime:
            return str(out)
        st.ensure_parent(key)
        info = stem_clean.clean_background(str(st.path(work(p.id, "audio48.wav"))), str(st.path(work(p.id, "sep/vocals.wav"))),
                                           str(raw), str(out), progress, regions,
                                           cache_dir=str(st.path(work(p.id, "sep/bgblocks"))))
        log.info("background cleaned for %s: %s", p.id, info)
        _forget_old_backgrounds(out.parent, out)
        return str(out)
    except Exception as exc:  # noqa: BLE001
        log.warning("background clean-up skipped for %s: %s", p.id, exc)
        return str(raw)


def dub_regions(db: Session, p: Project) -> list[tuple[int, int]]:
    """Where dub voices play (see scene_mix.dub_regions)."""
    st = get_storage()
    rows = []
    for s in _segs(db, p.id):
        if s.kind not in AUDIO_KINDS or not s.active_audio_id or s.status == "rejected":
            continue
        a = db.get(SegmentAudio, s.active_audio_id)
        if a and st.exists(a.storage_key):
            rows.append((s.kind, a.source or "", s.start_ms, s.end_ms, str(st.path(a.storage_key))))
    return scene_mix.dub_regions(rows)


def _sound_levels(db: Session, p: Project, segs: list[Segment]) -> dict[str, float]:
    """Audio levelling for laughs, screams...: each sits on its speaker's dub level (see services/sounds.py)."""
    st = get_storage()

    def path_of(s):
        a = db.get(SegmentAudio, s.active_audio_id) if s.active_audio_id else None
        return st.path(a.storage_key) if a and st.exists(a.storage_key) else None

    try:
        return sounds.level_gains(segs, path_of, st.path(work(p.id, "sep/vocals.wav")))
    except Exception as exc:  # noqa: BLE001  levelling never blocks the mix
        log.warning("sound levelling skipped for %s: %s", p.id, exc)
        return {}


def blend_mode(p: Project) -> str:
    """Scene blend (app/audio/blend.py): project settings mix.blend = off | natural | strong. On (natural) by default."""
    m = ((p.settings or {}).get("mix") or {}).get("blend", blend.DEFAULT_MODE)
    return m if m in blend.MODES else blend.DEFAULT_MODE


def default_duck_db(p: Project) -> float:
    """With the scene blend on, every line already sits at the level the actor spoke it, against a background that
    has had the voice taken out: only a light dip is needed. The old 12 dB dip made the scene vanish under each line."""
    return 4.0 if blend_mode(p) != "off" else 12.0


def _blend_clips(db: Session, p: Project, clips: list[mixer.ClipSpec], segs: list[Segment], sources: dict[str, str],
                 level: dict[str, float], progress=None) -> list[mixer.ClipSpec]:
    """Swap every generated or uploaded line for its scene-blended copy (cached in work/blend); see
    audio/scene_mix.blend_clips (shared with the offline quality benchmark). Never blocks the mix."""
    st = get_storage()
    lines = {s.id: scene_mix.LineInfo(s.speaker_id or "", s.kind, s.start_ms, s.end_ms) for s in segs}
    return scene_mix.blend_clips(clips, lines, sources, level, st.path(work(p.id, "sep/vocals.wav")), blend_mode(p),
                                 st.path(pkey(p.id, "work", "blend")), progress, p.id,
                                 st.path(work(p.id, "audio48.wav")))


def build_clips(db: Session, p: Project, progress=None) -> list[mixer.ClipSpec]:
    st = get_storage()
    tracks = db.query(Track).filter_by(project_id=p.id).order_by(Track.order).all()
    default_track = next((t.id for t in tracks if t.type == "main_character"), tracks[0].id if tracks else "")
    clips = []
    segs = _segs(db, p.id)
    level = _sound_levels(db, p, segs)
    sources: dict[str, str] = {}
    for s in segs:
        if s.kind not in AUDIO_KINDS or not s.active_audio_id or s.status == "rejected":
            continue
        a = db.get(SegmentAudio, s.active_audio_id)
        if not a or not st.exists(a.storage_key):
            continue
        path = st.path(a.storage_key)
        sources[s.id] = a.source or ""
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
                                    gain_db=(s.gain_db or 0.0) + level.get(s.id, 0.0), fade_out_ms=max(s.cut_off_ms or 0, s.fade_out_ms or 0), fade_in_ms=s.fade_in_ms or 0, seg_id=s.id))
    return _blend_clips(db, p, clips, segs, sources, level, progress)


def run_mix(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    st = get_storage()
    tracks = [mixer.TrackSpec(t.id, t.gain_db, t.pan, t.mute, t.solo, t.ducks_background) for t in db.query(Track).filter_by(project_id=p.id)]
    mo = (p.settings or {}).get("mix", {})
    opt = mixer.MixOptions(duck_db=float(mo.get("duck_db", default_duck_db(p))), profile=(p.settings or {}).get("qc_profile", "web"),
                           custom_profile=(p.settings or {}).get("custom_profile"), bed_gain_db=float(mo.get("bed_gain_db", 0)))
    out_dir = str(st.path(pkey(p.id, "mix")))
    clock = [time.perf_counter()]

    def lap() -> float:  # seconds since the last lap: where a slow mix spends its time is written to the log and the step result
        now_ = time.perf_counter()
        d, clock[0] = now_ - clock[0], now_
        return round(d, 1)

    c.progress(0.02, "Cleaning background", force=True)
    bg = background_for_mix(p, lambda f: c.progress(0.02 + 0.03 * f, "Cleaning background"), dub_regions(db, p))
    t_bg = lap()
    c.progress(0.05, "Matching voices to the scene", force=True)
    clips = build_clips(db, p, lambda f: c.progress(0.05 + 0.1 * f, "Matching voices to the scene"))
    t_clips = lap()
    c.progress(0.15, "Mixing", force=True)
    res = mixer.render(p.duration_ms, tracks, clips, bg, out_dir, opt, lambda f: c.progress(0.15 + 0.85 * f, "Mixing"))
    t_mix = lap()
    info = {"mix": res.mix, "dialogue": res.dialogue, "bed": res.bed, "me_bed": res.me_bed, "stems": res.stems,
            "gain_db": res.gain_db, "measured": res.measured, "final": res.final, "samples": res.length_samples}
    put_artifact(db, p.id, "mix", "mix", pkey(p.id, "mix", "mix.wav"), c.chain, info)
    c.progress(0.99, "Listening checks", force=True)
    flagged = _listening_checks(db, p, info)
    secs = {"background": t_bg, "scene_blend": t_clips, "mixing": t_mix, "listening_checks": lap()}
    log.info("mix of %s took %s s", p.id, secs)
    return {"gain_db": round(res.gain_db, 2), "lufs": round(res.final.get("lufs", 0), 2), "listening_issues": flagged, "seconds": secs}


def _listening_checks(db: Session, p: Project, info: dict) -> int | None:
    """Final-mix listening checks (qc/mixcheck.py) right after every mix, so the QC tab shows them without an export.
    Never fails the mix."""
    from app.qc import engine

    try:
        issues = engine.check_final_mix(db, p, info)
        engine.persist_mix_checks(db, p.id, issues)
        return len(issues)
    except Exception as exc:  # noqa: BLE001
        log.warning("listening checks skipped for %s: %s: %s", p.id, type(exc).__name__, str(exc)[:200])
        return None


_ = (dsvc, Voice, vsvc, _pool_lock)
