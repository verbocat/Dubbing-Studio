"""Tracks, overlaps, QC, media/peaks/exports, subtitle preview, delivery bulk."""
from __future__ import annotations

import json
import mimetypes

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import rate_limit
from app.api.segments import apply_edit, ctx, load_seg, seg_out
from app.audio import ff
from app.auth.provider import Access, CurrentUser, current_user, get_access
from app.connectors import registry
from app.connectors.base import PermanentError, TransientError, run_connector
from app.core.errors import ApiError, not_found
from app.core.timebase import ms_to_s, s_to_ms
from app.db.base import SessionLocal, get_db
from app.exports import builders, subtitles
from app.jobs.queue import get_queue
from app.models import Artifact, MediaAsset, Project, QcIssue, QcRun, Segment, Speaker, Track
from app.pipeline.context import get_artifact
from app.pipeline.steps_export import _cues, export_files
from app.qc import engine
from app.services import qc_bridge
from app.services.common import audit, pkey
from app.services.languages import AUTO, name_of, normalize
from app.storage.local import get_storage, sign_url, verify_signed

router = APIRouter(tags=["studio"])
TRACK_TYPES = ("main_character", "supporting", "background_voices", "narration", "effects", "custom")


# ---------------------------------------------------------------- tracks
def track_out(t: Track, n: int = 0) -> dict:
    return {"id": t.id, "name": t.name, "type": t.type, "color": t.color, "order": t.order, "gain_db": t.gain_db, "pan": t.pan, "mute": t.mute,
            "solo": t.solo, "locked": t.locked, "ducks_background": t.ducks_background, "fx": t.fx, "segments": n}


@router.get("/projects/{project_id}/tracks")
def tracks(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    from sqlalchemy import func

    counts = dict(db.query(Segment.track_id, func.count(Segment.id)).filter_by(project_id=a.project.id).group_by(Segment.track_id).all())
    return {"items": [track_out(t, counts.get(t.id, 0)) for t in db.query(Track).filter_by(project_id=a.project.id).order_by(Track.order, Track.name)]}


@router.post("/projects/{project_id}/tracks")
def create_track(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    typ = body.get("type", "custom")
    if typ not in TRACK_TYPES:
        raise ApiError(422, "Unknown track type.", "bad_type")
    n = db.query(Track).filter_by(project_id=a.project.id).count()
    t = Track(project_id=a.project.id, name=str(body.get("name") or f"Track {n + 1}")[:80], type=typ, color=body.get("color", "#5b6cff"), order=n,
              gain_db=-6.0 if typ == "background_voices" else 0.0, ducks_background=typ not in ("background_voices", "effects"))
    db.add(t)
    db.flush()
    return track_out(t)


@router.patch("/projects/{project_id}/tracks/{tid}")
def patch_track(tid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    t = db.get(Track, tid)
    if not t or t.project_id != a.project.id:
        raise not_found("track")
    for k, lo, hi in (("gain_db", -60, 12), ("pan", -1, 1)):
        if k in body:
            v = float(body[k])
            if not lo <= v <= hi:
                raise ApiError(422, f"{k} must be between {lo} and {hi}.", "bad_value")
            setattr(t, k, v)
    for k in ("name", "color", "mute", "solo", "locked", "ducks_background", "fx", "order"):
        if k in body:
            if k in ("name", "order", "color", "locked", "ducks_background", "fx", "type"):
                a.require_manage()
            setattr(t, k, body[k])
    if "type" in body and body["type"] in TRACK_TYPES:
        a.require_manage()
        t.type = body["type"]
    return track_out(t)


@router.delete("/projects/{project_id}/tracks/{tid}")
def delete_track(tid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    t = db.get(Track, tid)
    if not t or t.project_id != a.project.id:
        raise not_found("track")
    other = db.query(Track).filter(Track.project_id == a.project.id, Track.id != tid, Track.type == "main_character").first()
    if not other:
        raise ApiError(409, "Keep at least one main track.", "last_track")
    db.query(Segment).filter_by(track_id=tid).update({"track_id": other.id})
    db.delete(t)
    return {"ok": True, "moved_to": other.id}


@router.post("/projects/{project_id}/tracks/assign")
def assign_tracks(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    t = db.get(Track, body.get("track_id"))
    if not t or t.project_id != a.project.id:
        raise not_found("track")
    n = 0
    for sid in body.get("segment_ids", []):
        s = db.get(Segment, sid)
        if s and s.project_id == a.project.id:
            apply_edit(db, a, s, {"track_id": t.id}, "moved to track")
            n += 1
    return {"count": n}


@router.post("/projects/{project_id}/stems")
def stems_export(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Re-mix and re-export stems now (e.g. after changing track gain/mute/solo)."""
    a.require_manage()
    j = get_queue().enqueue(db, a.project.id, {"from_step": "mix", "force": True}, a.user.id)
    return {"job_id": j.id}


# ---------------------------------------------------------------- overlaps
@router.get("/projects/{project_id}/overlaps")
def overlaps(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    sus = db.query(Segment).filter_by(project_id=a.project.id, suspect_overlap=True).order_by(Segment.start_ms).all()
    spk, voices = ctx(db, a.project)
    groups: dict[str, list] = {}
    for s in db.query(Segment).filter(Segment.project_id == a.project.id, Segment.overlap_group_id.isnot(None)):
        groups.setdefault(s.overlap_group_id, []).append(s.id)
    return {"suspects": [seg_out(s, spk, voices, a.project.dub_lang) for s in sus], "groups": groups}


@router.post("/projects/{project_id}/segments/{sid}/overlap/assisted-split", dependencies=[Depends(rate_limit("ai_help", 30))])
def assisted_split(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Ask the LLM to transcribe each speaker of a suspect region separately. Proposal only; the editor confirms."""
    s = load_seg(db, a, sid)
    a.require_manage()
    st = get_storage()
    llm = registry.get("llm")
    speakers = [x.name for x in db.query(Speaker).filter_by(project_id=a.project.id)]
    audio = None
    if llm.name != "fake":
        audio = str(st.ensure_parent(pkey(a.project.id, "work", f"ov_{s.id}.wav")))
        ff.ffmpeg(["-i", str(st.path(pkey(a.project.id, "work", "sep", "vocals.wav"))), "-ss", f"{s.start_ms / 1000:.3f}", "-t", f"{s.dur_ms / 1000:.3f}", audio])
    res = run_connector(llm, "transcribe_overlap", lambda: llm.transcribe_overlap(audio or "", speakers), units=1, project_id=a.project.id)
    return {"proposal": [{"speaker": k, "text": v, "start": ms_to_s(s.start_ms), "end": ms_to_s(s.end_ms)} for k, v in res.items()],
            "note": "Nothing was changed. Confirm each line to add it."}


@router.post("/projects/{project_id}/segments/{sid}/overlap/clear")
def clear_suspect(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    s = load_seg(db, a, sid)
    s.suspect_overlap = False
    return {"ok": True}


# ---------------------------------------------------------------- delivery bulk
@router.post("/projects/{project_id}/delivery/bulk")
def delivery_bulk(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_write()
    q = db.query(Segment).filter_by(project_id=a.project.id)
    q = q.filter(Segment.speaker_id == body["speaker_id"]) if body.get("speaker_id") else q.filter(Segment.id.in_(body.get("segment_ids") or ["-"]))
    n = 0
    for s in q.all():
        if a.segment_allowed(s):
            apply_edit(db, a, s, {"delivery": body.get("delivery", {})}, body.get("reason", "bulk delivery"))
            n += 1
    return {"count": n}


# ---------------------------------------------------------------- QC
def issue_out(i: QcIssue) -> dict:
    return {"id": i.id, "segment_id": i.segment_id, "area": i.area, "check": i.check, "severity": i.severity, "at": ms_to_s(i.at_ms), "message": i.message,
            "fix": i.fix, "status": i.status, "waive_reason": i.waive_reason}


@router.get("/projects/{project_id}/qc")
def qc_list(segment_id: str = "", status: str = "open", a: Access = Depends(get_access), db: Session = Depends(get_db)):
    q = db.query(QcIssue).filter_by(project_id=a.project.id)
    if segment_id:
        q = q.filter_by(segment_id=segment_id)
    if status:
        q = q.filter_by(status=status)
    items = sorted(q.limit(2000).all(), key=lambda i: ({"blocker": 0, "major": 1, "minor": 2, "info": 3}[i.severity], i.at_ms))
    run = db.query(QcRun).filter_by(project_id=a.project.id).order_by(QcRun.created_at.desc()).first()
    return {"items": [issue_out(i) for i in items], "blockers": engine.open_blockers(db, a.project.id), "last_run": run.created_at.isoformat() if run else None,
            "stage": run.stage if run else None}


@router.post("/projects/{project_id}/qc/run", dependencies=[Depends(rate_limit("qc", 20))])
def qc_run(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Run QC now (premix, dialogue only). `segment_ids` limits it to changed lines. Paid checks only when asked for."""
    a.require_write()
    opts = {k: bool(body[k]) for k in ("roundtrip", "backtranslate") if k in body}
    ids = body.get("segment_ids") or None
    res = qc_bridge.run_stage(db, a.project, "premix", ids, opts)
    audit(db, a.user.id, "qc.run", a.project.id, scope=len(ids or []), **opts)
    return res


@router.post("/projects/{project_id}/qc/estimate")
def qc_estimate(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    n = db.query(Segment).filter(Segment.project_id == a.project.id, Segment.kind == "dialogue").count()
    n = len(body["segment_ids"]) if body.get("segment_ids") else n
    return {"lines": n, "roundtrip_usd": round(n * 0.004, 3) if body.get("roundtrip") else 0, "backtranslate_usd": round(n * 0.002, 3) if body.get("backtranslate") else 0}


@router.post("/projects/{project_id}/qc/{iid}/waive")
def qc_waive(iid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    i = db.get(QcIssue, iid)
    if not i or i.project_id != a.project.id:
        raise not_found("issue")
    reason = str(body.get("reason", "")).strip()
    if len(reason) < 3:
        raise ApiError(422, "Give a short reason for waiving this issue.", "reason_required")
    i.status, i.waive_reason = "waived", reason[:250]
    audit(db, a.user.id, "qc.waive", a.project.id, iid, reason=reason[:100])
    return issue_out(i)


@router.post("/projects/{project_id}/export")
def export_now(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Export after QC blockers were fixed or waived."""
    a.require_manage()
    if engine.open_blockers(db, a.project.id) > 0:
        raise ApiError(409, "QC still has blockers. Fix them or waive them with a reason first.", "qc_blockers")
    if not get_artifact(db, a.project.id, "mix"):
        raise ApiError(409, "Mix the project first (start the pipeline).", "no_mix")
    files = export_files(db, a.project)
    audit(db, a.user.id, "export", a.project.id, files=len(files))
    return {"files": files}


@router.get("/projects/{project_id}/qc/report.{fmt}")
def qc_report(fmt: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    issues = db.query(QcIssue).filter_by(project_id=a.project.id).all()
    key = pkey(a.project.id, "export", f"qc_report_now.{fmt}")
    if fmt == "xlsx":
        get_storage().write_bytes(key, builders.qc_xlsx(issues))
    elif fmt == "pdf":
        get_storage().write_bytes(key, builders.qc_pdf(a.project, issues))
    else:
        raise ApiError(404, "Report formats are xlsx and pdf.", "bad_format")
    return {"url": sign_url(key, a.user.id)}


# ---------------------------------------------------------------- exports list / downloads / media
@router.get("/projects/{project_id}/exports")
def exports(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    if a.role not in ("admin", "coordinator"):
        raise ApiError(403, "Only a coordinator can download exports.", "forbidden")
    rows = db.query(Artifact).filter(Artifact.project_id == a.project.id, Artifact.name.like("export:%")).order_by(Artifact.name).all()
    return {"items": [{"name": r.name[7:], "size": r.meta.get("size", 0), "url": sign_url(r.path, a.user.id)} for r in rows]}


@router.get("/projects/{project_id}/media")
def media_urls(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    st = get_storage()
    m = db.get(MediaAsset, a.project.media_asset_id) if a.project.media_asset_id else None
    out = {}
    if m and m.status == "ready":
        out["video"] = sign_url(m.storage_key, a.user.id)
    for name, key in (("original_audio", pkey(a.project.id, "work", "audio48.wav")), ("vocals", pkey(a.project.id, "work", "sep", "vocals.wav")),
                      ("background", pkey(a.project.id, "work", "sep", "background.wav")), ("mix", pkey(a.project.id, "mix", "mix.wav")),
                      ("dialogue", pkey(a.project.id, "mix", "dialogue.wav"))):
        if st.exists(key):
            out[name] = sign_url(key, a.user.id)
    return out


@router.get("/projects/{project_id}/peaks/{name}")
def peaks(name: str, buckets: int = 2000, a: Access = Depends(get_access)):
    keys = {"original": pkey(a.project.id, "work", "audio48.wav"), "vocals": pkey(a.project.id, "work", "sep", "vocals.wav"),
            "background": pkey(a.project.id, "work", "sep", "background.wav"), "mix": pkey(a.project.id, "mix", "mix.wav")}
    if name not in keys:
        raise ApiError(404, "Unknown waveform.", "not_found")
    st = get_storage()
    if not st.exists(keys[name]):
        raise ApiError(404, "That audio is not ready yet.", "not_ready")
    buckets = max(100, min(8000, buckets))
    src = st.path(keys[name])
    cache = st.ensure_parent(pkey(a.project.id, "work", f"peaks_{name}_{buckets}.json"))
    if cache.exists() and cache.stat().st_mtime >= src.stat().st_mtime:
        return json.loads(cache.read_text())
    data = {"peaks": ff.peaks(src, buckets), "duration": ms_to_s(a.project.duration_ms)}
    cache.write_text(json.dumps(data))
    return data


def _subtitle_tracks(p: Project, db: Session) -> list[dict]:
    """Every subtitle language this project can show: the dub, the original speech, and each extra language."""
    segs = db.query(Segment).filter_by(project_id=p.id).all()
    out = [{"code": p.dub_lang, "name": name_of(p.dub_lang), "kind": "dub", "ready": any((s.translation or "").strip() for s in segs)},
           {"code": p.source_lang, "name": name_of(p.source_lang) if p.source_lang != AUTO else "Original speech", "kind": "source",
            "ready": any((s.text or "").strip() for s in segs)}]
    for lang in p.subtitle_langs or []:
        if lang in (p.source_lang, p.dub_lang):
            continue
        out.append({"code": lang, "name": name_of(lang), "kind": "extra",
                    "ready": any(((s.extra_translations or {}).get(lang) or "").strip() for s in segs)})
    return out


@router.get("/projects/{project_id}/subtitles")
def subtitle_tracks(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    p = a.project
    return {"items": _subtitle_tracks(p, db), "default": (p.settings or {}).get("subtitle_default", "")}


@router.post("/projects/{project_id}/subtitles/{lang}/generate", dependencies=[Depends(rate_limit("subtitles", 10))])
def subtitle_generate(lang: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Add a subtitle language after the project was made (or make it again): translates the original lines.
    Uses the translation service, so it may cost money on a paid one."""
    a.require_manage()
    p = a.project
    code = normalize(lang)
    if not code or code == AUTO:
        raise ApiError(400, "Choose a language.", "bad_language")
    if code in (p.source_lang, p.dub_lang):
        return {"items": _subtitle_tracks(p, db), "translated": 0}
    segs = db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms, Segment.end_ms).all()
    if not any((s.text or "").strip() for s in segs):
        raise ApiError(409, "There are no transcribed lines yet. Wait for the transcription to finish.", "not_ready")
    from app.pipeline.steps_text import translate_subtitles

    try:
        n = translate_subtitles(p, segs, code, f"subs:{p.id}", None)
    except (TransientError, PermanentError) as exc:
        raise ApiError(502, f"The translation service could not make {name_of(code)} subtitles: {str(exc)[:160]}", "translate_failed") from exc
    if code not in (p.subtitle_langs or []):
        p.subtitle_langs = [*(p.subtitle_langs or []), code]
    audit(db, a.user.id, "subtitles.generate", p.id, lang=code, lines=n)
    return {"items": _subtitle_tracks(p, db), "translated": n}


@router.put("/projects/{project_id}/subtitles/default")
def subtitle_default(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Which subtitle the exported video shows at start ("" = none; every language is still inside as a track)."""
    a.require_manage()
    p = a.project
    code = normalize(str(body.get("lang") or ""))
    if code and code not in {t["code"] for t in _subtitle_tracks(p, db)}:
        raise ApiError(400, "That subtitle language is not in this project.", "bad_language")
    p.settings = {**(p.settings or {}), "subtitle_default": code}
    return {"default": code}


@router.get("/projects/{project_id}/subtitles/{lang}")
def subtitle_preview(lang: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    p = a.project
    segs = db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms).all()
    kind = "source" if lang == p.source_lang else "dub" if lang == p.dub_lang else "extra"
    cues = _cues(segs, kind, lang, p)
    return {"cues": [{"start": ms_to_s(c.start_ms), "end": ms_to_s(c.end_ms), "text": c.text} for c in cues],
            "issues": [{"start": ms_to_s(c.start_ms), "message": m} for c, m in subtitles.reading_issues(cues, lang)]}


# ---------------------------------------------------------------- file serving (signed, expiring, Range)
files_router = APIRouter(tags=["files"])


@files_router.get("/files/{key:path}")
def serve_file(key: str, exp: int, uid: str, sig: str, request: Request):
    if not verify_signed(key, exp, uid, sig):
        raise ApiError(403, "This link has expired. Reload the page to get a new one.", "link_expired")
    st = get_storage()
    if not st.exists(key):
        raise ApiError(404, "That file was not found.", "not_found")
    path = st.path(key)
    mt = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if key.endswith(".media"):
        mt = "video/mp4"  # browsers sniff the container; mp4 is the common case
    headers = {"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"}
    if "/export/" in key:
        headers["Content-Disposition"] = f'attachment; filename="{path.name}"'
    return FileResponse(path, media_type=mt, headers=headers)


_ = (SessionLocal, Project, s_to_ms)


@router.get("/loudness-profiles")
def loudness_profiles(user: CurrentUser = Depends(current_user)):
    from app.audio.loudness import PROFILES

    return {"items": [{"id": k, "target_lufs": v.target_lufs, "tol_lu": v.tol_lu, "true_peak_max": v.true_peak_max} for k, v in PROFILES.items()]
            + [{"id": "custom", "target_lufs": None, "tol_lu": None, "true_peak_max": None}]}


@router.get("/projects/{project_id}/segments/{sid}/words")
def segment_words(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Source word timings inside this line, in seconds, for word-level navigation."""
    s = load_seg(db, a, sid)
    return {"items": [{"text": w.get("text", ""), "start": ms_to_s(int(w.get("start_ms", 0))), "end": ms_to_s(int(w.get("end_ms", 0)))}
                      for w in (s.words or []) if isinstance(w, dict)]}


@router.post("/projects/estimate")
def project_estimate(body: dict, user: CurrentUser = Depends(current_user)):
    """Rough cost before a project exists: from media length, mode and chosen connectors. Fakes cost nothing."""
    minutes = max(0.0, float(body.get("duration_s", 0)) / 60)
    mode = body.get("mode", "ai_only")
    rates = {"separation": 0.02, "transcription": 0.40 / 60, "translation": 0.05, "llm": 0.04, "tts": 0.18}
    lines = []
    total = 0.0
    for kind, per_min in rates.items():
        name = registry.configured_name(kind)
        cost = 0.0 if name == "fake" else round(minutes * per_min * (1.5 if mode != "ai_only" and kind in ("llm", "tts") else 1), 3)
        total += cost
        lines.append({"service": kind, "provider": name, "usd": cost})
    return {"minutes": round(minutes, 2), "lines": lines, "total_usd": round(total, 3), "note": "Estimate only; fake connectors are free."}
