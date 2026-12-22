from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session, object_session

from app.api.deps import page_out, rate_limit
from app.audio import ff
from app.audio import fx as fxm
from app.auth.provider import Access, CurrentUser, current_user, get_access
from app.connectors import registry
from app.connectors.base import run_connector
from app.core.brand import scrub
from app.core.errors import ApiError, conflict, forbidden, not_found
from app.core.text import sanitize, strip_tags, validate_tags, word_diff
from app.core.timebase import ms_to_s, s_to_ms
from app.db.base import get_db
from app.jobs.queue import get_queue
from app.models import Comment, Project, Segment, SegmentAudio, SegmentRevision, Speaker, Take, Track, Voice
from app.models.core import now
from app.models.ops import Job, JobStep
from app.pipeline import timing
from app.services import delivery as dsvc
from app.services import status as sm
from app.services import tts as tsvc
from app.services import voices as vsvc
from app.services.common import audit, notify, pkey
from app.services.languages import get_language
from app.storage.local import get_storage, sign_url

router = APIRouter(tags=["segments"])
KINDS = ("dialogue", "background_voice", "effort_non_speech")
EDITABLE = {"translation", "start", "end", "speaker_id", "track_id", "kind", "speed", "gain_db", "voice_override_id", "delivery", "cut_off_ms", "fade_in_ms", "fade_out_ms", "text", "fx"}


# ----------------------------------------------------------------------------- output shape
def fit_info(seg: Segment, voice: Voice | None, lang: str, busy: bool = False) -> dict:
    f = dict(seg.fit or {})
    cps = tsvc.cps_for(voice, lang)
    est = timing.estimate_ms(seg.translation, cps) if seg.translation else 0
    measured = f.get("final_ms") or f.get("measured_ms") or 0
    ref = shown_ms(seg, est, measured, busy)
    band = timing.band(ref, seg.dur_ms) if ref else "none"
    ls = f.get("lip_sync") if isinstance(f.get("lip_sync"), dict) else {}
    if ls.get("in_sync") is False and band != "none":  # fits the slot but starts/ends > 0.5 s off the original: not green
        worst = max(abs(int(ls.get("start_gap_ms") or 0)), abs(int(ls.get("end_gap_ms") or 0)))
        band = "red" if worst > 1000 else ("amber" if band == "green" else band)
    return {"slot_ms": seg.dur_ms, "est_ms": est, "measured_ms": measured, "shown_ms": ref, "band": band,
            "sync": {k: ls[k] for k in ("start_gap_ms", "end_gap_ms", "in_sync") if k in ls},
            "rate": f.get("rate", 1.0), "tempo": f.get("tempo", 1.0), "overrun_ms": f.get("overrun_ms", 0), "extend_ms": f.get("extend_ms", 0), "cps": round(cps, 1)}


# ----------------------------------------------------------------------------- the line's fit bar
# The bar (list meter, timeline strip) is set ONCE when the line's text is chosen ("Use this", typing, Replace): that value
# is pinned. Regenerate, the fit step and the mix never move it while they run. When the new audio is finished (the job no
# longer works on the line) the real length replaces the pinned value only if it truly differs: by more than
# PIN_TOLERANCE_MS (or 3 % of the slot), or it lands in a different colour band.
PIN_TOLERANCE_MS = 150
PIN_FIELDS = {"translation", "speed", "voice_override_id", "speaker_id", "kind", "delivery"}


def _text_key(t: str) -> str:
    return hashlib.sha1((t or "").encode("utf-8")).hexdigest()[:12]


def _close(a: int, b: int, slot: int) -> bool:
    return abs(a - b) <= max(PIN_TOLERANCE_MS, int(slot * 0.03)) and timing.band(a, slot) == timing.band(b, slot)


def shown_ms(seg: Segment, est: int, measured: int, busy: bool) -> int:
    """The one length every bar draws for this line (see the note above)."""
    f = seg.fit or {}
    fresh = bool(measured) and not seg.audio_stale
    pin = f.get("shown_ms")
    if not isinstance(pin, (int, float)) or pin <= 0 or not (busy or f.get("shown_text") == _text_key(seg.translation)):
        return measured if fresh else est
    pin = int(pin)
    if busy or not fresh:
        return pin
    return pin if _close(pin, measured, seg.dur_ms) else measured


def pin_bar(s: Segment, ms: int) -> None:
    s.fit = {**(s.fit or {}), "shown_ms": int(ms), "shown_text": _text_key(s.translation)}


def unpin_bar(s: Segment) -> None:
    f = dict(s.fit or {})
    f.pop("shown_ms", None)
    f.pop("shown_text", None)
    s.fit = f


# ----------------------------------------------------------------------------- back to the settings the audio was made with
# A change to how the line is voiced (text, voice, speed, delivery ...) marks the audio out of date. Setting it back must
# clear that again: the audio still matches. So the settings the fresh audio was made with are remembered at the first
# change (fit.fresh) and every later edit compares against them.
_AUDIO_KEYS = ("translation", "voice_override_id", "speed", "delivery", "start_ms", "end_ms", "kind", "speaker_id")


def _audio_sig(s: Segment) -> str:
    snap = _snap(s)
    d = dsvc.effective(s.delivery).model_dump()  # what the voice is told; who set it (AI or person) does not change the audio
    snap["delivery"] = {k: d.get(k) for k in ("emotion", "intensity", "pace", "volume", "tags")}
    return hashlib.sha1(json.dumps({k: snap[k] for k in _AUDIO_KEYS}, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def _fresh_state(db: Session, p: Project, s: Segment) -> dict | None:
    """What a line with up-to-date audio looks like right now, or None when its audio is already out of date."""
    if s.audio_stale or not s.active_audio_id:
        return None
    return {"sig": _audio_sig(s), "audio": s.active_audio_id, "status": s.status, "reason": s.status_reason or "",
            "shown_ms": fit_info(s, _voice_of(db, p, s), p.dub_lang)["shown_ms"], "pin": [(s.fit or {}).get("shown_ms"), (s.fit or {}).get("shown_text")]}


def _remember_fresh_audio(s: Segment, fresh: dict | None, ch: set[str]) -> None:
    if fresh and ch & set(_AUDIO_KEYS):
        s.fit = {**(s.fit or {}), "fresh": fresh}


def _back_to_fresh_audio(s: Segment) -> bool:
    f = dict(s.fit or {})
    fresh = f.get("fresh")
    if not s.audio_stale or not isinstance(fresh, dict) or fresh.get("audio") != s.active_audio_id or fresh.get("sig") != _audio_sig(s):
        return False
    s.audio_stale = False
    if s.status == "in_review" and fresh.get("status") in ("audio_rendered", "approved"):
        s.status, s.status_reason = fresh["status"], fresh.get("reason", "")
        if s.status == "approved":
            s.approved_revision = s.revision  # the same words, voice and delivery that were approved
    pin, key = (fresh.get("pin") or [None, None])[:2]
    f.pop("fresh", None)
    if pin is None:
        f.pop("shown_ms", None)
        f.pop("shown_text", None)
    else:
        f["shown_ms"], f["shown_text"] = pin, key
    s.fit = f
    return True


def _voice_of(db: Session, p: Project, s: Segment) -> Voice | None:
    vid = s.voice_override_id
    if not vid and s.speaker_id:
        sp = db.get(Speaker, s.speaker_id)
        vid = sp.voice_id if sp else None
    return db.get(Voice, vid) if vid else None


def current_shown(db: Session, p: Project, s: Segment) -> int:
    return fit_info(s, _voice_of(db, p, s), p.dub_lang)["shown_ms"]


def _ai_only(seg: Segment) -> bool:
    """AI only has no approval step, so "changed since approval" never applies there."""
    db = object_session(seg)
    if db is None:
        return False
    cache = db.info.setdefault("ai_only_projects", {})
    if seg.project_id not in cache:
        cache[seg.project_id] = db.query(Project.mode).filter_by(id=seg.project_id).scalar() == "ai_only"
    return cache[seg.project_id]


# what is happening to a line right now, shown on its tag instead of its last saved status
STEP_ORDER = ["upload", "extract", "separate", "transcribe", "speakers", "segment", "translate", "fit_text", "review", "voice",
              "fit_audio", "mix", "qc_export", "download"]
VOICED_KINDS = ("dialogue", "background_voice", "effort_non_speech")


def _activity(seg: Segment) -> str:
    """'translating', 'voicing' (making new audio) or 'mixing' while a queued or running job works on this line, else ''."""
    db = object_session(seg)
    if db is None:
        return ""
    cache = db.info.setdefault("line_activity", {})
    if seg.project_id not in cache:
        jobs = db.query(Job).filter(Job.project_id == seg.project_id, Job.status.in_(["queued", "running"])).all()
        lines: dict[str, str] = {}
        pipeline_step = ""
        for j in jobs:
            pl = j.payload or {}
            step = j.current_step or ""
            if j.kind == "regen":
                ids = pl.get("segment_ids") or []
                if ids and db.query(JobStep.id).filter_by(job_id=j.id, step="mix", status="done").first():
                    continue  # the new audio is in the final mix; refreshing the export files does not hold up the line
                voicing = "voice" in (pl.get("only_steps") or []) and step in ("", "voice")
                for i in ids:
                    if voicing or lines.get(i) != "voicing":
                        lines[i] = "voicing" if voicing else "mixing"
            elif j.kind == "pipeline":
                pipeline_step = step or pl.get("from_step") or "upload"
        cache[seg.project_id] = (lines, pipeline_step)
    lines, pstep = cache[seg.project_id]
    if seg.id in lines:
        return lines[seg.id]
    if pstep in STEP_ORDER:
        k = STEP_ORDER.index(pstep)
        if k <= STEP_ORDER.index("translate") and not (seg.translation or "").strip() and seg.kind != "effort_non_speech":
            return "translating"
        if pstep == "voice" and (seg.translation or "").strip() and seg.kind in VOICED_KINDS and (seg.audio_stale or not seg.active_audio_id):
            return "voicing"
    return ""


def seg_out(seg: Segment, spk: dict[str, Speaker] | None = None, voices: dict[str, Voice] | None = None, lang: str = "hi") -> dict:
    sp = (spk or {}).get(seg.speaker_id)
    v = (voices or {}).get(seg.voice_override_id or (sp.voice_id if sp else None))
    act = _activity(seg)
    return {
        "id": seg.id, "speaker": sp.name if sp else "", "start": ms_to_s(seg.start_ms), "end": ms_to_s(seg.end_ms), "text": seg.text,
        "translation": seg.translation,
        "speaker_id": seg.speaker_id, "track_id": seg.track_id, "idx": seg.idx, "kind": seg.kind, "status": seg.status,
        "status_reason": scrub(seg.status_reason), "revision": seg.revision, "delivery": seg.delivery or {}, "voice_override_id": seg.voice_override_id,
        "speed": seg.speed, "gain_db": seg.gain_db, "fx": fxm.clean(seg.fx), "fade_in_ms": seg.fade_in_ms or 0, "fade_out_ms": seg.fade_out_ms or 0, "overlap_group_id": seg.overlap_group_id, "suspect_overlap": seg.suspect_overlap,
        "cut_off_ms": seg.cut_off_ms, "audio_stale": seg.audio_stale, "active_audio_id": seg.active_audio_id, "has_audio": bool(seg.active_audio_id),
        "approved_revision": seg.approved_revision, "changed_since_approval": bool(seg.approved_revision and seg.approved_revision != seg.revision) and not _ai_only(seg),
        "locked": seg.locked, "lock_user_id": seg.lock_user_id if seg.lock_expires and seg.lock_expires > now() else None,
        "assigned_to": seg.assigned_to, "confidence": seg.confidence, "fit": fit_info(seg, v, lang, act in ("voicing", "mixing")),
        "extra_translations": seg.extra_translations or {}, "activity": act,
    }


def ctx(db: Session, p: Project):
    spk = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    voices = {v.id: v for v in db.query(Voice).filter(Voice.id.in_([s.voice_id for s in spk.values() if s.voice_id] +
                                                                  [x[0] for x in db.query(Segment.voice_override_id).filter(Segment.project_id == p.id, Segment.voice_override_id.isnot(None)).distinct()]))}
    return spk, voices


def load_seg(db: Session, a: Access, sid: str) -> Segment:
    s = db.get(Segment, sid)
    if not s or s.project_id != a.project.id:
        raise not_found("line")
    return s


def can_write(a: Access, s: Segment) -> None:
    a.require_write()
    if not a.segment_allowed(s):
        raise forbidden("This line is not assigned to you.")


def _snap(s: Segment) -> dict:
    return {"translation": s.translation, "text": s.text, "start_ms": s.start_ms, "end_ms": s.end_ms, "speaker_id": s.speaker_id,
            "track_id": s.track_id, "kind": s.kind, "speed": s.speed, "gain_db": s.gain_db, "voice_override_id": s.voice_override_id,
            "delivery": s.delivery, "cut_off_ms": s.cut_off_ms, "fx": s.fx or {}}


def _check_same_speaker(db: Session, s: Segment, start: int, end: int, spk: str | None, kind: str) -> None:
    if kind != "dialogue" or not spk:
        return
    clash = db.query(Segment).filter(Segment.project_id == s.project_id, Segment.speaker_id == spk, Segment.kind == "dialogue",
                                     Segment.id != s.id, Segment.start_ms < end, Segment.end_ms > start).first()
    if clash:
        raise ApiError(422, f"This speaker already talks at that time (line {clash.idx + 1}). Merge the two lines, or move one of them.",
                       "same_speaker_overlap")


def apply_edit(db: Session, a: Access, s: Segment, body: dict, reason: str = "") -> set[str]:
    p = a.project
    now_ = now()
    if s.lock_user_id and s.lock_user_id != a.user.id and s.lock_expires and s.lock_expires > now_:
        raise ApiError(423, "Someone else is editing this line right now. Try again in a moment.", "locked_by_other")
    if s.locked and not body.get("unlock") and set(body) - {"unlock", "revision", "force", "reason"}:
        raise ApiError(423, "This line is locked. Unlock it to make changes.", "locked")
    if "revision" in body and body["revision"] != s.revision and not body.get("force"):
        raise ApiError(409, "Someone changed this line since you opened it. Reload it, or overwrite with their version.", "revision_conflict")
    before = _snap(s)
    fresh_before = _fresh_state(db, p, s)
    ch: set[str] = set()
    if "translation" in body:
        t = sanitize(str(body["translation"]))[:2000]
        bad = validate_tags(t)
        if bad:
            raise ApiError(422, f"These provider tags look wrong: {', '.join(bad[:3])}. Tags look like [laughs].", "bad_tags")
        if t != s.translation:
            s.translation = t
            ch.add("translation")
            if s.kind == "effort_non_speech" and not t.strip():
                s.active_audio_id, s.audio_stale = None, False  # no text: this sound keeps the ORIGINAL audio (made on Regenerate)
                s.status_reason = "non-speech: keep original"  # someone chose this: never auto-dubbed again
            elif s.kind == "effort_non_speech":
                s.status_reason = "non-speech: dub"
    if "text" in body:
        if not a.can_edit_all:
            raise forbidden("Only a coordinator can change the source text.")
        t = sanitize(str(body["text"]))
        if t != s.text:
            s.text = t
            ch.add("source")
    if "start" in body or "end" in body:
        st_ = s_to_ms(body.get("start", ms_to_s(s.start_ms)))
        en = s_to_ms(body.get("end", ms_to_s(s.end_ms)))
        if en - st_ < 100 or st_ < 0 or (p.duration_ms and en > p.duration_ms + 50):
            raise ApiError(422, "The line must be at least 0.1 s long and inside the video.", "bad_timing")
        spk = body.get("speaker_id", s.speaker_id)
        _check_same_speaker(db, s, st_, en, spk, body.get("kind", s.kind))
        if (st_, en) != (s.start_ms, s.end_ms):
            s.start_ms, s.end_ms = st_, en
            ch |= {"start_ms", "end_ms"}
    if "speaker_id" in body and body["speaker_id"] != s.speaker_id:
        sp = db.get(Speaker, body["speaker_id"])
        if not sp or sp.project_id != p.id:
            raise ApiError(422, "That speaker is not in this project.", "bad_speaker")
        _check_same_speaker(db, s, s.start_ms, s.end_ms, sp.id, s.kind)
        old = db.get(Speaker, s.speaker_id) if s.speaker_id else None
        old_track = db.get(Track, s.track_id) if s.track_id else None
        s.speaker_id = sp.id
        if not old_track or (old and old_track.name == old.name and old_track.type == "main_character"):
            t = db.query(Track).filter_by(project_id=p.id, name=sp.name, type="main_character").first()
            if t:
                s.track_id = t.id
        ch.add("speaker_id")
    if "track_id" in body and body["track_id"] != s.track_id:
        t = db.get(Track, body["track_id"]) if body["track_id"] else None
        if body["track_id"] and (not t or t.project_id != p.id):
            raise ApiError(422, "That track is not in this project.", "bad_track")
        if t and t.locked:
            raise ApiError(423, "That track is locked.", "track_locked")
        s.track_id = body["track_id"]
        ch.add("track_id")
    if "kind" in body and body["kind"] != s.kind:
        if body["kind"] not in KINDS:
            raise ApiError(422, "Kind must be dialogue, background_voice or effort_non_speech.", "bad_kind")
        s.kind = body["kind"]
        ch.add("kind")
    for key, lo, hi in (("speed", 0.7, 1.5), ("gain_db", -24.0, 12.0)):
        if key in body:
            v = float(body[key])
            if not lo <= v <= hi:
                raise ApiError(422, f"{key} must be between {lo} and {hi}.", "bad_value")
            if v != getattr(s, key):
                setattr(s, key, v)
                ch.add(key if key == "speed" else "gain_db")
    if "fx" in body:
        new_fx = fxm.clean(body["fx"] if isinstance(body["fx"], dict) else {})
        if new_fx != fxm.clean(s.fx):
            s.fx = new_fx  # an instant tweak: the take stays, so nothing goes stale and nothing is paid for
            ch.add("fx")
    for fk in ("fade_in_ms", "fade_out_ms"):
        if fk in body:
            setattr(s, fk, max(0, min(5000, int(body[fk]))))
    if "cut_off_ms" in body:
        s.cut_off_ms = max(0, min(2000, int(body["cut_off_ms"])))
        ch.add("cut_off_ms")
    if "voice_override_id" in body and body["voice_override_id"] != s.voice_override_id:
        if body["voice_override_id"]:
            v = db.get(Voice, body["voice_override_id"])
            if not v:
                raise ApiError(422, "That voice was not found.", "bad_voice")
            vsvc.ensure_in_account(db, v, a.user.id)  # a library voice must be in the account before it can speak
        s.voice_override_id = body["voice_override_id"] or None
        ch.add("voice_override_id")
    if "delivery" in body:
        d = dsvc.clean(body["delivery"], "human")
        if d != s.delivery:
            s.delivery = d
            ch.add("delivery")
    if not ch:
        return ch
    _remember_fresh_audio(s, fresh_before, ch)
    after = _snap(s)
    db.add(SegmentRevision(segment_id=s.id, revision=s.revision + 1, user_id=a.user.id,
                           before={k: v for k, v in before.items() if before[k] != after[k]},
                           after={k: v for k, v in after.items() if before[k] != after[k]}, reason=(reason or body.get("reason", ""))[:250]))
    s.revision += 1
    sm.on_edit(s, ch, a.role)
    if _back_to_fresh_audio(s):
        pass  # every setting is back to what the current audio was made with: nothing is out of date, the bar is the real one
    elif ch & (PIN_FIELDS - {"delivery"}):
        pin_bar(s, fit_info(s, _voice_of(db, p, s), p.dub_lang)["est_ms"])  # the bar shows the new text's length, once
    elif "delivery" in ch and fresh_before:
        # how a line is acted (emotion, pace, volume) says nothing reliable about its new length: the bar keeps showing
        # the audio there is until Regenerate measures the new one (it used to jump to a text estimate, 12.1 s for 3.5 s)
        pin_bar(s, fresh_before["shown_ms"])
    if s.status in ("changes_requested", "needs_review") and ch & {"translation", "start_ms", "speed"}:
        s.status, s.status_reason = "in_review", ""
    if s.status == "draft" and s.translation:
        s.status = "translated"
    if p.mode == "ai_only" and s.translation.strip() and s.status in ("in_review", "changes_requested", "needs_review", "translated"):
        s.status, s.status_reason, s.approved_revision = "approved", "", s.revision  # AI only: there is no review step
    s.fit = {**(s.fit or {}), "shortens": 0, **({"person_text": True} if "translation" in ch else {})}  # a person's words are never made longer by the AI
    return ch


# ----------------------------------------------------------------------------- list / get
@router.get("/projects/{project_id}/segments")
def list_segments(page: int = 1, page_size: int = 500, status: str = "", speaker_id: str = "", q: str = "", band: str = "",
                  stale: bool = False, needs_review: bool = False, mine: bool = False, start: float | None = None, end: float | None = None,
                  a: Access = Depends(get_access), db: Session = Depends(get_db)):
    page_size = max(1, min(5000, page_size))
    qq = db.query(Segment).filter_by(project_id=a.project.id)
    if not a.can_edit_all and a.role != "viewer":
        sc = a.scope or {}
        conds = [Segment.assigned_to == a.user.id]
        if sc.get("all"):
            conds.append(Segment.id.isnot(None))
        if sc.get("speaker_ids"):
            conds.append(Segment.speaker_id.in_(sc["speaker_ids"]))
        if "start_ms" in sc:
            conds.append(Segment.start_ms.between(sc["start_ms"], sc.get("end_ms", 10**12)))
        qq = qq.filter(or_(*conds))
    if status:
        qq = qq.filter(Segment.status.in_(status.split(",")))
    if speaker_id:
        qq = qq.filter(Segment.speaker_id == speaker_id)
    if q:
        qq = qq.filter(or_(Segment.text.ilike(f"%{q}%"), Segment.translation.ilike(f"%{q}%")))
    if stale:
        qq = qq.filter(Segment.audio_stale.is_(True), Segment.kind != "effort_non_speech")
    if needs_review:
        qq = qq.filter(or_(Segment.status.in_(["needs_review", "changes_requested"]), Segment.suspect_overlap.is_(True)))
    if mine:
        qq = qq.filter(Segment.assigned_to == a.user.id)
    if start is not None:
        qq = qq.filter(Segment.end_ms >= s_to_ms(start))
    if end is not None:
        qq = qq.filter(Segment.start_ms <= s_to_ms(end))
    total = qq.count()
    rows = qq.order_by(Segment.start_ms, Segment.end_ms).offset((page - 1) * page_size).limit(page_size).all()
    spk, voices = ctx(db, a.project)
    items = [seg_out(s, spk, voices, a.project.dub_lang) for s in rows]
    if band:
        items = [i for i in items if i["fit"]["band"] in band.split(",")]
    return page_out(items, total, page, page_size)


@router.get("/projects/{project_id}/segments/{sid}")
def get_segment(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


@router.patch("/projects/{project_id}/segments/{sid}")
def patch_segment(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    unknown = set(body) - EDITABLE - {"revision", "force", "reason", "unlock", "regenerate"}
    if unknown:
        raise ApiError(422, f"These fields cannot be changed: {', '.join(sorted(unknown))}.", "bad_field")
    if body.get("unlock"):
        s.locked = False
    apply_edit(db, a, s, body)
    out = {}
    if body.get("regenerate"):
        out["job_id"] = _regen(db, a, [s.id])
    spk, voices = ctx(db, a.project)
    return {**seg_out(s, spk, voices, a.project.dub_lang), **out}


class LockIn(BaseModel):
    lock: bool = True


@router.post("/projects/{project_id}/segments/{sid}/lock")
def soft_lock(sid: str, body: LockIn, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    if body.lock:
        if s.lock_user_id and s.lock_user_id != a.user.id and s.lock_expires and s.lock_expires > now():
            raise ApiError(423, "Someone else is editing this line right now.", "locked_by_other")
        s.lock_user_id, s.lock_expires = a.user.id, now() + timedelta(seconds=90)
    elif s.lock_user_id == a.user.id:
        s.lock_user_id = s.lock_expires = None
    return {"ok": True}


@router.post("/projects/{project_id}/segments/{sid}/pin")
def pin_segment(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Lock or unlock an approved line (Ctrl+L)."""
    s = load_seg(db, a, sid)
    can_write(a, s)
    s.locked = bool(body.get("locked", not s.locked))
    return {"locked": s.locked}


# ----------------------------------------------------------------------------- status actions
@router.post("/projects/{project_id}/segments/{sid}/approve")
def approve(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    if s.kind != "effort_non_speech" and not s.translation.strip():
        raise ApiError(422, "Write the translation before approving this line.", "empty_translation")
    sm.transition(s, "approved" if s.status != "audio_rendered" else "audio_rendered", a.role)
    s.approved_revision = s.revision
    audit(db, a.user.id, "segment.approve", a.project.id, s.id, revision=s.revision)
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


class ChangeReq(BaseModel):
    body: str


@router.post("/projects/{project_id}/segments/{sid}/request-changes")
def request_changes(sid: str, body: ChangeReq, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    sm.transition(s, "changes_requested", a.role, sanitize(body.body)[:200])
    db.add(Comment(project_id=a.project.id, segment_id=s.id, user_id=a.user.id, body=sanitize(body.body)[:2000], kind="change_request"))
    target = s.assigned_to if s.assigned_to and s.assigned_to != a.user.id else a.project.owner_id
    if target != a.user.id:
        notify(db, target, f"Changes requested on line {s.idx + 1}.", a.project.id)
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


@router.get("/projects/{project_id}/segments/{sid}/history")
def history(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    rows = db.query(SegmentRevision).filter_by(segment_id=s.id).order_by(SegmentRevision.revision.desc()).limit(100).all()
    return {"items": [{"revision": r.revision, "user_id": r.user_id, "before": r.before, "after": r.after, "reason": r.reason,
                       "created_at": r.created_at.isoformat(),
                       "diff": word_diff(r.before.get("translation", ""), r.after.get("translation", "")) if "translation" in r.after else []} for r in rows]}


def _restore(db: Session, a: Access, s: Segment, fields: dict, reason: str) -> None:
    body = {}
    if "translation" in fields:
        body["translation"] = fields["translation"]
    for k in ("speed", "gain_db", "fx", "kind", "delivery", "voice_override_id", "cut_off_ms", "speaker_id", "track_id"):
        if k in fields:
            body[k] = fields[k]
    if "start_ms" in fields or "end_ms" in fields:
        body["start"] = ms_to_s(fields.get("start_ms", s.start_ms))
        body["end"] = ms_to_s(fields.get("end_ms", s.end_ms))
    apply_edit(db, a, s, body, reason)


@router.post("/projects/{project_id}/segments/{sid}/undo")
def undo(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    last = db.query(SegmentRevision).filter(SegmentRevision.segment_id == s.id, SegmentRevision.reason.notlike("undo%")).order_by(SegmentRevision.revision.desc()).first()
    if not last or not last.before:
        raise ApiError(409, "There is nothing to undo on this line.", "nothing_to_undo")
    _restore(db, a, s, last.before, f"undo of revision {last.revision}")
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


@router.post("/projects/{project_id}/segments/{sid}/revert")
def revert(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    target = int(body.get("revision", 0))
    revs = db.query(SegmentRevision).filter(SegmentRevision.segment_id == s.id, SegmentRevision.revision > target).order_by(SegmentRevision.revision.desc()).all()
    if not revs:
        raise ApiError(409, "That is already the current version.", "nothing_to_undo")
    merged: dict = {}
    for r in revs:  # walk back: the earliest `before` for each field wins
        merged.update(r.before)
    _restore(db, a, s, merged, f"revert to revision {target}")
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


# ----------------------------------------------------------------------------- structure edits
@router.post("/projects/{project_id}/segments")
def create_segment(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Add a line (used by 'Add overlapping line'). Same-speaker overlap is rejected."""
    a.require_manage()
    sp = db.get(Speaker, body.get("speaker_id"))
    if not sp or sp.project_id != a.project.id:
        raise ApiError(422, "Pick a speaker from this project.", "bad_speaker")
    st_, en = s_to_ms(body["start"]), s_to_ms(body["end"])
    if en - st_ < 100:
        raise ApiError(422, "The line must be at least 0.1 s long.", "bad_timing")
    kind = body.get("kind", "dialogue")
    probe = Segment(project_id=a.project.id, id="new", start_ms=st_, end_ms=en)
    _check_same_speaker(db, probe, st_, en, sp.id, kind)
    track = db.get(Track, body.get("track_id")) if body.get("track_id") else db.query(Track).filter_by(project_id=a.project.id, name=sp.name, type="main_character").first()
    s = Segment(project_id=a.project.id, speaker_id=sp.id, track_id=track.id if track else None, start_ms=st_, end_ms=en,
                text=sanitize(body.get("text", "")), translation=sanitize(body.get("translation", "")), kind=kind,
                status="translated" if body.get("translation") else "draft", audio_stale=True)
    others = db.query(Segment).filter(Segment.project_id == a.project.id, Segment.speaker_id != sp.id, Segment.start_ms < en, Segment.end_ms > st_).all()
    if others:
        from app.models import OverlapGroup

        gid = next((o.overlap_group_id for o in others if o.overlap_group_id), None)
        if not gid:
            g = OverlapGroup(project_id=a.project.id, start_ms=min(st_, *[o.start_ms for o in others]), end_ms=max(en, *[o.end_ms for o in others]))
            db.add(g)
            db.flush()
            gid = g.id
            for o in others:
                o.overlap_group_id = gid
        s.overlap_group_id = gid
    if a.project.mode == "ai_plus_linguist" and s.translation:
        s.status = "in_review"
    db.add(s)
    db.flush()
    db.add(SegmentRevision(segment_id=s.id, revision=1, user_id=a.user.id, before={}, after={"created": True}, reason="line added"))
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


@router.delete("/projects/{project_id}/segments/{sid}")
def delete_segment(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    s = load_seg(db, a, sid)
    audit(db, a.user.id, "segment.delete", a.project.id, s.id, text=s.text[:60])
    db.delete(s)
    return {"ok": True}


@router.post("/projects/{project_id}/segments/{sid}/split")
def split(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    at = s_to_ms(body["at"])
    if not s.start_ms + 200 < at < s.end_ms - 200:
        raise ApiError(422, "Pick a split point inside the line, at least 0.2 s from each edge.", "bad_split")
    words = s.words or []
    left_w = [w for w in words if w["end_ms"] <= at + 30] if words else []
    right_w = words[len(left_w):] if words else []
    ratio = (at - s.start_ms) / s.dur_ms
    tw = s.translation.split()
    cut = max(1, min(len(tw) - 1, round(len(tw) * ratio))) if len(tw) > 1 else len(tw)
    new = Segment(project_id=s.project_id, speaker_id=s.speaker_id, track_id=s.track_id, start_ms=at, end_ms=s.end_ms, kind=s.kind,
                  text=" ".join(w["text"] for w in right_w) if right_w else s.text.split(" ", len(s.text.split()) // 2)[-1],
                  translation=" ".join(tw[cut:]), status=s.status if s.status != "audio_rendered" else "in_review", words=right_w,
                  delivery=s.delivery, voice_override_id=s.voice_override_id, audio_stale=True, assigned_to=s.assigned_to)
    s.end_ms = at - 10
    s.text = " ".join(w["text"] for w in left_w) if left_w else " ".join(s.text.split()[:len(s.text.split()) // 2])
    s.translation = " ".join(tw[:cut])
    s.words = left_w
    s.revision += 1
    sm.on_edit(s, {"end_ms", "translation"}, a.role)
    if a.project.mode == "ai_only":  # AI only has no review step: both halves only wait for their new voice
        for half in (s, new):
            if half.translation.strip():
                half.status, half.status_reason, half.approved_revision = "approved", "", half.revision
    db.add(new)
    db.flush()
    for i, x in enumerate(db.query(Segment).filter_by(project_id=s.project_id).order_by(Segment.start_ms, Segment.end_ms)):
        x.idx = i
    db.add(SegmentRevision(segment_id=s.id, revision=s.revision, user_id=a.user.id, before={}, after={"split_at": at}, reason="split"))
    spk, voices = ctx(db, a.project)
    return {"items": [seg_out(s, spk, voices, a.project.dub_lang), seg_out(new, spk, voices, a.project.dub_lang)]}


def _join(db: Session, a: Access, s: Segment, nxt: Segment) -> dict:
    """Join `nxt` (the later line) into `s` (the earlier one). The earlier line keeps its id; the audio has to be made again."""
    s.end_ms = max(s.end_ms, nxt.end_ms)
    s.text = f"{s.text} {nxt.text}".strip()
    s.translation = f"{s.translation} {nxt.translation}".strip()
    s.words = (s.words or []) + (nxt.words or [])
    s.revision += 1
    sm.on_edit(s, {"end_ms", "translation"}, a.role)
    if a.project.mode == "ai_only" and s.translation.strip():  # AI only has no review step: the joined line only waits for its new voice
        s.status, s.status_reason, s.approved_revision = "approved", "", s.revision
    db.add(SegmentRevision(segment_id=s.id, revision=s.revision, user_id=a.user.id, before={}, after={"merged": nxt.id}, reason="merge"))
    db.delete(nxt)
    db.flush()
    for i, x in enumerate(db.query(Segment).filter_by(project_id=s.project_id).order_by(Segment.start_ms, Segment.end_ms)):
        x.idx = i
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


@router.post("/projects/{project_id}/segments/{sid}/merge")
def merge(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    nxt = db.query(Segment).filter(Segment.project_id == s.project_id, Segment.start_ms >= s.start_ms, Segment.id != s.id,
                                   Segment.speaker_id == s.speaker_id, Segment.kind == s.kind).order_by(Segment.start_ms).first()
    if not nxt:
        raise ApiError(422, "There is no later line from the same speaker to merge with.", "nothing_to_merge")
    return _join(db, a, s, nxt)


FAR_APART_MS = 5000


@router.post("/projects/{project_id}/segments/merge-pair")
def merge_pair(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Join any two lines the user picked. Different speakers are refused; lines more than 5 s apart need `force`."""
    x, y = load_seg(db, a, str(body.get("first", ""))), load_seg(db, a, str(body.get("second", "")))
    if x.id == y.id:
        raise ApiError(422, "Pick two different lines.", "bad_merge")
    can_write(a, x)
    can_write(a, y)
    s, nxt = sorted((x, y), key=lambda z: (z.start_ms, z.end_ms))
    if s.speaker_id != nxt.speaker_id:
        raise ApiError(422, "These two lines are spoken by different speakers, so their voices cannot be joined.", "different_speakers")
    if s.kind != nxt.kind:
        raise ApiError(422, "A spoken line and a sound line cannot be joined.", "different_kinds")
    gap = nxt.start_ms - s.end_ms
    if gap > FAR_APART_MS and not body.get("force"):
        raise ApiError(409, f"These lines are {gap / 1000:.1f} seconds apart. Join them anyway?", "far_apart")
    return _join(db, a, s, nxt)


# ----------------------------------------------------------------------------- audio: regenerate, upload, takes
def _regen(db: Session, a: Access, ids: list[str]) -> str:
    for sid in ids:
        s = db.get(Segment, sid)
        if s:
            pin_bar(s, current_shown(db, a.project, s))  # keep what the bar shows now; it may change once, when the audio is done
            s.audio_stale = True
            s.fit = {**(s.fit or {}), "force_tts": True}
    steps = ["voice", "fit_audio", "mix"]
    if a.project.mode == "ai_only" and a.project.state in ("exported", "qc_blocked"):
        steps += ["qc_export", "download"]  # AI only has no sign-off: the finished files follow the edit by themselves
    j = get_queue().enqueue(db, a.project.id, {"segment_ids": ids, "only_steps": steps, "draft": True}, a.user.id, kind="regen")
    db.info.pop("line_activity", None)  # the lines' tags must show the new job
    return j.id


@router.post("/projects/{project_id}/remix", dependencies=[Depends(rate_limit("regen", 60))])
def remix(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Rebuild the final mix (and, for AI only, the exported files) after volume or voice tweaks. Local work, no voice service is called."""
    a.require_write()
    steps = ["mix"]
    if a.project.mode == "ai_only" and a.project.state in ("exported", "qc_blocked"):
        steps += ["qc_export", "download"]
    j = get_queue().enqueue(db, a.project.id, {"segment_ids": [], "only_steps": steps, "draft": True}, a.user.id, kind="regen")
    return {"job_id": j.id}


@router.post("/projects/{project_id}/segments/{sid}/regenerate", dependencies=[Depends(rate_limit("regen", 60))])
def regenerate(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    if not s.translation.strip() and s.kind != "effort_non_speech":
        raise ApiError(422, "Write the translation before generating a voice.", "empty_translation")
    return {"job_id": _regen(db, a, [s.id])}


@router.post("/projects/{project_id}/segments/{sid}/audio", dependencies=[Depends(rate_limit("audio_upload", 30))])
async def upload_audio(sid: str, file: UploadFile = File(...), a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    st = get_storage()
    tmp = Path(st.root, f"tmp_{uuid.uuid4().hex}.bin")
    try:
        n = 0
        with open(tmp, "wb") as f:
            while chunk := await file.read(1 << 20):
                n += len(chunk)
                if n > 50 * 1024 * 1024:
                    raise ApiError(413, "That recording is larger than 50 MB.", "too_large")
                f.write(chunk)
        try:
            info = ff.probe(tmp)
        except ff.FFError as e:
            raise ApiError(422, str(e), "invalid_audio") from e
        dur = info["duration_ms"]
        if dur < 200 or dur > max(120_000, s.dur_ms * 4):
            raise ApiError(422, "The recording must be between 0.2 s and 2 minutes, and not far longer than the line.", "bad_duration")
        aid = uuid.uuid4().hex[:16]
        key = pkey(a.project.id, "seg", s.id, f"{aid}.wav")
        out = st.ensure_parent(key)
        # convert to the internal format and normalise loudness (single pass, streamed)
        ff.ffmpeg(["-i", str(tmp), "-vn", "-ac", "1", "-ar", "48000", "-af", "loudnorm=I=-20:TP=-2:LRA=11", "-c:a", "pcm_s16le", str(out)])
        x = ff.fade_edges(ff.trim_silence(ff.read_wav(out)), 8)
        ff.write_wav(out, x)
        d = int(len(x) * 1000 / 48000)
    finally:
        tmp.unlink(missing_ok=True)
    row = SegmentAudio(id=aid, segment_id=s.id, storage_key=key, source="uploaded", duration_ms=d, meta={"original": Path(file.filename or "").name[:80]})
    db.add(row)
    db.add(Take(segment_id=s.id, audio_id=aid, label="uploaded recording"))
    s.active_audio_id, s.audio_stale = aid, False
    s.fit = {**(s.fit or {}), "measured_ms": d, "final_ms": d, "rate": 1.0, "tempo": 1.0, "overrun_ms": max(0, d - s.dur_ms)}
    unpin_bar(s)
    db.add(SegmentRevision(segment_id=s.id, revision=s.revision + 1, user_id=a.user.id, before={}, after={"audio": "uploaded"}, reason="own audio uploaded"))
    s.revision += 1
    if s.status in ("audio_rendered", "approved"):
        s.status, s.status_reason = "in_review", "changed since last approval"
    audit(db, a.user.id, "segment.audio_upload", a.project.id, s.id)
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


@router.get("/projects/{project_id}/segments/{sid}/takes")
def takes(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    rows = db.query(Take, SegmentAudio).join(SegmentAudio, SegmentAudio.id == Take.audio_id).filter(Take.segment_id == s.id).order_by(Take.created_at).all()
    return {"items": [{"id": t.id, "audio_id": au.id, "label": t.label, "source": au.source, "duration": ms_to_s(au.duration_ms),
                       "active": au.id == s.active_audio_id, "url": sign_url(au.storage_key, a.user.id), "created_at": t.created_at.isoformat()} for t, au in rows]}


@router.post("/projects/{project_id}/segments/{sid}/takes/{audio_id}/activate")
def activate_take(sid: str, audio_id: str, body: dict | None = None, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Use an earlier or later take of this line. Free: no voice is generated. With {"stale": true} the take is put back
    but the line stays marked out of date (used by Undo when that take did not match the line's text either)."""
    s = load_seg(db, a, sid)
    can_write(a, s)
    au = db.get(SegmentAudio, audio_id)
    if not au or au.segment_id != s.id:
        raise not_found("take")
    s.active_audio_id = au.id
    s.audio_stale = bool((body or {}).get("stale"))
    s.fit = {**(s.fit or {}), "measured_ms": au.duration_ms, "final_ms": au.duration_ms, "overrun_ms": max(0, au.duration_ms - s.dur_ms)}
    unpin_bar(s)  # a take the user picked: the bar shows its real length right away
    s.revision += 1
    db.add(SegmentRevision(segment_id=s.id, revision=s.revision, user_id=a.user.id, before={}, after={"take": au.id}, reason="take switched"))
    spk, voices = ctx(db, a.project)
    return seg_out(s, spk, voices, a.project.dub_lang)


def tweaked_key(pid: str, sid: str, au: SegmentAudio, tweaks: dict) -> str:
    """Storage key of the clip with the tweaks applied; it is made now if it does not exist yet."""
    st = get_storage()
    key = pkey(pid, "work", f"fx/{sid}_{au.id}_{fxm.key(tweaks)}.wav")
    if not st.exists(key):
        if not st.exists(au.storage_key):
            raise ApiError(404, "This line's audio file is missing.", "no_audio")
        try:
            fxm.render(st.path(au.storage_key), st.ensure_parent(key), tweaks)
        except ff.FFError as e:
            raise ApiError(422, "These tweaks could not be applied to this line's audio.", "fx_failed") from e
        fxm.forget_old(Path(st.path(key)).parent, f"{sid}_")
    return key


@router.get("/projects/{project_id}/segments/{sid}/audio-url")
def audio_url(sid: str, pitch: float | None = None, tempo: float | None = None, bass: float | None = None, treble: float | None = None,
              a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """The line's audio. With pitch / tempo / bass / treble given it is a live preview of those tweaks (nothing is saved);
    otherwise it is the line's saved tweaks. The tweaked copy is made here in about a tenth of a second and cached."""
    s = load_seg(db, a, sid)
    au = db.get(SegmentAudio, s.active_audio_id) if s.active_audio_id else None
    if not au:
        raise ApiError(404, "This line has no audio yet.", "no_audio")
    asked = {k: v for k, v in (("pitch", pitch), ("tempo", tempo), ("bass", bass), ("treble", treble)) if v is not None}
    tweaks = fxm.clean(asked) if asked else fxm.clean(s.fx)
    if not tweaks:
        return {"url": sign_url(au.storage_key, a.user.id), "duration": ms_to_s(au.duration_ms)}
    key = tweaked_key(a.project.id, s.id, au, tweaks)
    return {"url": sign_url(key, a.user.id), "duration": ms_to_s(au.duration_ms / tweaks.get("tempo", 1.0))}


# ----------------------------------------------------------------------------- script tab
@router.post("/projects/{project_id}/segments/{sid}/fit")
def fit_preview(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Live fit meter for arbitrary text, no writes."""
    s = load_seg(db, a, sid)
    text = sanitize(str(body.get("text", s.translation)))
    spk, voices = ctx(db, a.project)
    v = voices.get(s.voice_override_id or (spk[s.speaker_id].voice_id if s.speaker_id in spk else None))
    cps = tsvc.cps_for(v, a.project.dub_lang)
    est = timing.estimate_ms(text, cps)
    plain = strip_tags(text)
    return {"est_ms": est, "slot_ms": s.dur_ms, "band": timing.band(est, s.dur_ms) if est else "none", "chars": len(plain), "words": len(plain.split()),
            "cps": round(cps, 1), "last_ms": (s.fit or {}).get("measured_ms", 0), "bad_tags": validate_tags(text)}


@router.post("/projects/{project_id}/segments/{sid}/script/paste")
def paste_preview(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Sanitise pasted text and show a word diff. Nothing is changed or generated."""
    s = load_seg(db, a, sid)
    new = sanitize(str(body.get("text", "")))
    spk, voices = ctx(db, a.project)
    v = voices.get(s.voice_override_id or (spk[s.speaker_id].voice_id if s.speaker_id in spk else None))
    est = timing.estimate_ms(new, tsvc.cps_for(v, a.project.dub_lang))
    return {"text": new, "diff": word_diff(s.translation, new), "bad_tags": validate_tags(new), "est_ms": est,
            "band": timing.band(est, s.dur_ms), "est_cost_usd": round(len(strip_tags(new)) * 0.0003, 4)}


@router.post("/projects/{project_id}/segments/{sid}/script/apply")
def paste_apply(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    edit = {"translation": body.get("text", ""), "reason": "pasted replacement"}
    if "revision" in body:
        edit["revision"] = body["revision"]
    apply_edit(db, a, s, edit, "pasted replacement")
    out = {}
    if body.get("regenerate"):
        out["job_id"] = _regen(db, a, [s.id])
    spk, voices = ctx(db, a.project)
    return {**seg_out(s, spk, voices, a.project.dub_lang), **out}


def _norm(t: str) -> str:
    return " ".join(strip_tags(t).replace("।", " ").replace(".", " ").replace(",", " ").replace("!", " ").replace("?", " ").split()).lower()


def ai_window(mode: str, slot_ms: int, cur_ms: int) -> tuple[int, int]:
    """How long (ms) an AI Help option should be. Shorten and lengthen aim to fill 90-100 % of the slot; when the line already
    sits on that side of the slot they simply go clearly shorter or longer. Rephrase keeps about the same length."""
    if mode == "lengthen":
        if cur_ms < slot_ms * 0.9:
            return int(slot_ms * 0.9), slot_ms
        return int(cur_ms * 1.08), int(cur_ms * 1.25)
    if mode == "shorten":
        if cur_ms > slot_ms:
            return int(slot_ms * 0.9), slot_ms
        return int(cur_ms * 0.7), int(cur_ms * 0.92)
    return int(cur_ms * 0.85), int(min(cur_ms * 1.15, max(slot_ms, cur_ms)))


@router.post("/projects/{project_id}/segments/{sid}/script/suggest", dependencies=[Depends(rate_limit("ai_help", 30))])
def ai_suggest(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Shorten / lengthen / rephrase options. Never applied automatically. Options that repeat the line, repeat each other or go the
    wrong way (a longer 'shorten') are dropped. The AI is given an exact length window (characters and words) that fills the slot;
    when none of its options lands in that window it is told how far off each one was and asked again (at most 3 calls).
    Options that fit come first; if nothing useful remains the reply says why."""
    s = load_seg(db, a, sid)
    can_write(a, s)
    mode = body.get("mode", "shorten")
    if mode not in ("shorten", "lengthen", "rephrase"):
        raise ApiError(422, "Mode must be shorten, lengthen or rephrase.", "bad_mode")
    if not s.translation.strip():
        raise ApiError(422, "This line has no translation yet.", "no_text")
    spk, voices = ctx(db, a.project)
    sp = spk.get(s.speaker_id)
    v = voices.get(s.voice_override_id or (sp.voice_id if sp else None))
    cps = tsvc.cps_for(v, a.project.dub_lang)
    cur_ms = timing.estimate_ms(s.translation, cps)
    lo_ms, hi_ms = ai_window(mode, s.dur_ms, cur_ms)
    lo_c, hi_c = max(1, round(lo_ms / 1000 * cps)), max(1, round(hi_ms / 1000 * cps))
    plain = strip_tags(s.translation)
    cur_c = len(plain)
    per_word = max(1.0, cur_c / max(1, len(plain.split())))  # characters per word in this language, from the line itself
    words = lambda c: max(1, round(c / per_word))  # noqa: E731
    ordered = db.query(Segment).filter(Segment.project_id == s.project_id, Segment.kind == "dialogue").order_by(Segment.start_ms).all()
    k = next((i for i, x in enumerate(ordered) if x.id == s.id), 0)
    around = [f"{(spk[x.speaker_id].name if x.speaker_id in spk else '?')}: {x.translation}" for x in ordered[max(0, k - 2):k + 3] if x.id != s.id and x.translation]
    who = ", ".join(x for x in [(sp.name if sp else ""), (sp.gender if sp else ""), (sp.age if sp else ""), (sp.notes if sp else "")] if x)
    emo = (s.delivery or {}).get("emotion") if isinstance(s.delivery, dict) else ""
    scene = f"{who}{'; says it ' + emo if emo and emo != 'neutral' else ''}"
    mid_c = (lo_c + hi_c) // 2
    diff = mid_c - cur_c
    change = (f"about {diff} characters (about {words(abs(diff))} words) MORE than now" if diff > 0
              else f"about {-diff} characters (about {words(abs(diff))} words) FEWER than now" if diff < 0 else "about as long as now")
    hint = (f"The voice has {s.dur_ms / 1000:.1f} seconds for this line and speaks about {cps:.0f} characters a second; the line now has "
            f"{cur_c} characters and needs about {cur_ms / 1000:.1f} seconds. EVERY option must have between {lo_c} and {hi_c} characters, "
            f"counting spaces (about {words(lo_c)} to {words(hi_c)} words), so it lasts {lo_ms / 1000:.1f} to {hi_ms / 1000:.1f} seconds: "
            f"that is {change}. Count the characters before you answer.")
    target = {"shorten": hi_c, "lengthen": mid_c}.get(mode, hi_c)
    llm = registry.get("llm")

    def good(o: str) -> bool:
        n, c = _norm(o), _norm(s.translation)
        est = timing.estimate_ms(o, cps)
        if not n or n == c:
            return False
        if mode == "shorten" and est >= cur_ms:
            return False
        if mode == "lengthen" and est <= cur_ms:
            return False
        return True

    def fits(o: str) -> bool:
        return lo_ms <= timing.estimate_ms(o, cps) <= hi_ms

    kept: list[str] = []
    extra = ""
    for _attempt in range(3):
        got = run_connector(llm, "shorten", lambda: llm.shorten(s.translation, target, a.project.dub_lang, mode, scene, around,
                                                                a.project.glossary, 3, hint + extra), units=1, project_id=a.project.id)
        got = [o for o in (got or []) if isinstance(o, str)]
        for o in got:
            if good(o) and all(_norm(o) != _norm(x) for x in kept):
                kept.append(o)
        if any(fits(o) for o in kept):
            break
        off = ", ".join(f"{len(strip_tags(o))} characters" for o in got[:3]) or "nothing usable"
        extra = (f" Your last options had {off}; that is wrong. They MUST have between {lo_c} and {hi_c} characters. "
                 + ("Only repeating the line or going the wrong way is not allowed. " if not kept else "")
                 + "Give clearly different wording of the right length.")
    mid_ms = (lo_ms + hi_ms) / 2
    kept.sort(key=lambda o: (not fits(o), abs(timing.estimate_ms(o, cps) - mid_ms)))

    def one(o: str) -> dict:
        est = timing.estimate_ms(o, cps)
        return {"text": o, "est_ms": est, "band": timing.band(est, s.dur_ms), "fits": fits(o),
                "pct": round(est / s.dur_ms * 100) if s.dur_ms else 0}

    out = [one(o) for o in kept[:3]]
    msg = note = ""
    if not out:
        words_now = len(plain.split())
        msg = ("This line is already very short, so there is little to cut. Try Rephrase." if mode == "shorten" and words_now <= 3
               else "The AI could not find clearly better wording for this line. Try another button, or edit the line by hand.")
    elif not any(o["fits"] for o in out):
        note = (f"None of these quite reaches the target of {lo_ms / 1000:.1f} to {hi_ms / 1000:.1f} s; they are the closest the AI found. "
                "Press the button again for new options, or adjust the line by hand.")
    return {"options": out, "slot_ms": s.dur_ms, "now_ms": cur_ms, "target_ms": [lo_ms, hi_ms], "message": msg, "note": note}


@router.post("/projects/{project_id}/segments/{sid}/delivery/suggest", dependencies=[Depends(rate_limit("ai_help", 30))])
def delivery_suggest(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    s = load_seg(db, a, sid)
    can_write(a, s)
    llm = registry.get("llm")
    spk, _ = ctx(db, a.project)
    from app.connectors.base import SpeakerProfile

    sp = spk.get(s.speaker_id)
    d = run_connector(llm, "analyze_delivery", lambda: llm.analyze_delivery(None, s.text, s.translation, [], SpeakerProfile(gender=sp.gender, age=sp.age, tone=sp.notes) if sp else None),
                      units=1, project_id=a.project.id)
    return {"delivery": dsvc.clean(d.model_dump(), "ai"), "tags": dsvc.EMOTION_TAGS}


# ----------------------------------------------------------------------------- bulk, review flow
class BulkIn(BaseModel):
    ids: list[str] = []
    speaker_id: str | None = None
    action: str
    value: dict = {}


@router.post("/projects/{project_id}/segments/bulk")
def bulk(body: BulkIn, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    q = db.query(Segment).filter_by(project_id=a.project.id)
    q = q.filter(Segment.speaker_id == body.speaker_id) if body.speaker_id else q.filter(Segment.id.in_(body.ids or ["-"]))
    segs = [s for s in q.all() if a.segment_allowed(s)]
    n = 0
    if body.action == "approve":
        for s in segs:
            if s.translation.strip() or s.kind == "effort_non_speech":
                try:
                    sm.transition(s, "approved" if s.status != "audio_rendered" else "audio_rendered", a.role)
                    s.approved_revision = s.revision
                    n += 1
                except ApiError:
                    pass
    elif body.action in ("gain", "fx", "acting"):
        v = body.value or {}
        for s in segs:
            if body.action == "gain":
                edit = {"gain_db": v.get("value", 0)}
            elif body.action == "fx":
                edit = {"fx": {**fxm.clean(s.fx), **{k: x for k, x in v.items() if k in fxm.LIMITS}}}  # only the sliders that were moved
                if v.get("reset"):
                    edit = {"fx": {}}
            else:
                edit = {"delivery": {**(s.delivery or {}), **{k: x for k, x in v.items() if k in ("emotion", "intensity", "pace", "volume")}}}
            apply_edit(db, a, s, edit, f"bulk {body.action}")
            n += 1
    elif body.action in ("track", "voice", "kind", "delivery"):
        a.require_manage() if body.action != "delivery" else None
        field = {"track": "track_id", "voice": "voice_override_id", "kind": "kind", "delivery": "delivery"}[body.action]
        for s in segs:
            apply_edit(db, a, s, {field: body.value.get("value")}, f"bulk {body.action}")
            n += 1
    elif body.action == "regenerate":
        ids = [s.id for s in segs if s.translation.strip()]
        return {"count": len(ids), "job_id": _regen(db, a, ids) if ids else None}
    else:
        raise ApiError(422, "Unknown bulk action.", "bad_action")
    return {"count": n}


@router.post("/projects/{project_id}/regenerate-stale")
def regenerate_stale(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    ids = [s.id for s in db.query(Segment).filter(Segment.project_id == a.project.id, Segment.audio_stale.is_(True), Segment.translation != "",
                                                   Segment.kind != "effort_non_speech").all() if a.segment_allowed(s)]
    return {"count": len(ids), "job_id": _regen(db, a, ids) if ids else None}


@router.post("/projects/{project_id}/submit")
def submit_batch(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Linguist hands a batch to the coordinator."""
    a.require_write()
    mine = [s for s in db.query(Segment).filter_by(project_id=a.project.id).all() if a.segment_allowed(s)]
    open_ = [s for s in mine if s.status in ("draft", "translated", "changes_requested", "needs_review")]
    for s in mine:
        if s.status in ("draft", "translated") and s.translation.strip():
            s.status = "in_review"
    notify(db, a.project.owner_id, f"{a.user.name or a.user.email} submitted a batch for '{a.project.name}'.", a.project.id)
    audit(db, a.user.id, "review.submit", a.project.id, count=len(mine))
    return {"submitted": len(mine), "still_open": len([s for s in open_ if s.status != "in_review"])}


@router.post("/projects/{project_id}/signoff")
def signoff(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Coordinator signs off: every line approved, then voice, mix, QC and export continue."""
    a.require_manage()
    segs = db.query(Segment).filter_by(project_id=a.project.id).all()
    unresolved = [s for s in segs if s.kind != "effort_non_speech" and s.status in ("draft", "needs_review", "changes_requested", "rejected")
                  or (s.kind != "effort_non_speech" and s.status in ("translated", "in_review") and not s.translation.strip())]
    if unresolved and not body.get("force"):
        raise conflict(f"{len(unresolved)} lines still need work. Resolve them, or sign off with 'force' to leave them out.", "unresolved_lines")
    for s in segs:
        if s.status in ("translated", "in_review") and s.translation.strip():
            s.status = "approved"
            s.approved_revision = s.revision
        elif s.status in ("needs_review", "changes_requested") and body.get("force") and s.translation.strip():
            s.status, s.status_reason = "approved", "approved at sign-off with open flag"
            s.approved_revision = s.revision
    audit(db, a.user.id, "review.signoff", a.project.id, forced=bool(body.get("force")))
    j = get_queue().enqueue(db, a.project.id, {"from_step": "voice", "force": True}, a.user.id)
    return {"job_id": j.id}


# ----------------------------------------------------------------------------- comments
@router.get("/projects/{project_id}/comments")
def comments(segment_id: str = "", a: Access = Depends(get_access), db: Session = Depends(get_db)):
    q = db.query(Comment).filter_by(project_id=a.project.id)
    if segment_id:
        q = q.filter_by(segment_id=segment_id)
    from app.models import User

    users = {u.id: u.name or u.email for u in db.query(User)}
    return {"items": [{"id": c.id, "segment_id": c.segment_id, "user_id": c.user_id, "user": users.get(c.user_id, ""), "body": c.body, "kind": c.kind,
                       "parent_id": c.parent_id, "resolved": c.resolved, "at": ms_to_s(c.at_ms) if c.at_ms is not None else None,
                       "created_at": c.created_at.isoformat()} for c in q.order_by(Comment.created_at).limit(500)]}


@router.post("/projects/{project_id}/comments")
def add_comment(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    text = sanitize(str(body.get("body", "")))[:2000]
    if not text:
        raise ApiError(422, "Write a comment first.", "empty")
    sid = body.get("segment_id")
    if sid:
        s = db.get(Segment, sid)
        if not s or s.project_id != a.project.id:
            raise not_found("line")
    c = Comment(project_id=a.project.id, segment_id=sid, user_id=a.user.id, body=text, parent_id=body.get("parent_id"),
                kind=body.get("kind", "comment") if body.get("kind") in ("comment", "marker") else "comment",
                at_ms=s_to_ms(body["at"]) if body.get("at") is not None else None)
    db.add(c)
    db.flush()
    return {"id": c.id}


@router.post("/projects/{project_id}/comments/{cid}/resolve")
def resolve_comment(cid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    c = db.get(Comment, cid)
    if not c or c.project_id != a.project.id:
        raise not_found("comment")
    c.resolved = True
    return {"ok": True}


_ = (current_user, CurrentUser, get_language, Voice)
