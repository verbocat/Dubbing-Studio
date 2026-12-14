from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.deps import page_out, paginate, rate_limit
from app.audio import ff
from app.auth.provider import Access, CurrentUser, current_user, get_access
from app.connectors import registry
from app.core.config import get_settings
from app.core.errors import ApiError, forbidden
from app.core.ids import random_name
from app.db.base import SessionLocal, get_db
from app.jobs.queue import get_queue
from app.models import (
    Job,
    JobEvent,
    JobStep,
    MediaAsset,
    Project,
    ProjectMember,
    Segment,
    Speaker,
    User,
    Voice,
)
from app.pipeline.runner import LABELS, ORDER
from app.services import voices as vsvc
from app.services.common import audit, notify
from app.services.languages import registry as lang_registry
from app.storage.local import free_disk_ok, get_storage, sign_url

log = logging.getLogger(__name__)

router = APIRouter(tags=["projects"])
MODES = ("ai_only", "ai_plus_linguist", "full_linguist")


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    source_lang: str = "en"
    dub_lang: str = "hi"
    subtitle_langs: list[str] = []
    mode: str = "ai_plus_linguist"
    glossary: list[dict] = []
    settings: dict = {}


def project_out(p: Project, db: Session, role: str = "") -> dict:
    a = db.get(MediaAsset, p.media_asset_id) if p.media_asset_id else None
    total = db.query(func.count(Segment.id)).filter_by(project_id=p.id).scalar() or 0
    done = db.query(func.count(Segment.id)).filter(Segment.project_id == p.id, Segment.status.in_(["approved", "audio_rendered"])).scalar() or 0
    last = db.query(Job).filter_by(project_id=p.id).order_by(Job.created_at.desc()).first()
    return {"id": p.id, "name": p.name, "mode": p.mode, "state": p.state, "source_lang": p.source_lang, "dub_lang": p.dub_lang,
            "subtitle_langs": p.subtitle_langs, "duration": p.duration_ms / 1000, "fps": p.fps, "settings": p.settings,
            "glossary": p.glossary, "pronunciations": p.pronunciations, "non_speech_rules": p.non_speech_rules,
            "media": {"id": a.id, "status": a.status, "size": a.size, "received": a.received, "name": a.original_name,
                      "has_video": (p.settings or {}).get("has_video")} if a else None,
            "segments": total, "approved": done, "role": role,
            "job": {"id": last.id, "status": last.status, "step": last.current_step, "error": last.error} if last else None,
            "created_at": p.created_at.isoformat(), "updated_at": p.updated_at.isoformat()}


@router.get("/languages")
def languages(user: CurrentUser = Depends(current_user)):
    return {"items": lang_registry()}


@router.get("/projects")
def list_projects(page: int = 1, page_size: int = 24, q: str = "", state: str = "", mode: str = "",
                  user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    off, n = paginate(page, page_size)
    qq = db.query(Project)
    if user.role != "admin":
        mine = db.query(ProjectMember.project_id).filter_by(user_id=user.id)
        qq = qq.filter(Project.id.in_(mine) | (Project.owner_id == user.id if user.role == "coordinator" else False))
    if q:
        qq = qq.filter(Project.name.ilike(f"%{q}%"))
    if state:
        qq = qq.filter(Project.state == state)
    if mode:
        qq = qq.filter(Project.mode == mode)
    total = qq.count()
    items = qq.order_by(Project.updated_at.desc()).offset(off).limit(n).all()
    return page_out([project_out(p, db, user.role) for p in items], total, page, n)


@router.post("/projects")
def create_project(body: ProjectIn, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    if user.role not in ("admin", "coordinator"):
        raise forbidden("Only a coordinator can create projects.")
    if body.mode not in MODES:
        raise ApiError(400, "Mode must be ai_only, ai_plus_linguist or full_linguist.", "bad_mode")
    if registry.uses_external_services() and not get_settings().workspace_consent:
        raise ApiError(403, "Your workspace has not agreed to send media to outside services. Ask an administrator to enable it.", "no_consent")
    p = Project(name=body.name.strip(), owner_id=user.id, mode=body.mode, source_lang=body.source_lang, dub_lang=body.dub_lang,
                subtitle_langs=[l for l in body.subtitle_langs if l != body.dub_lang], glossary=body.glossary,
                settings={"qc_profile": "web", **body.settings})
    db.add(p)
    db.flush()
    db.add(ProjectMember(project_id=p.id, user_id=user.id, role="coordinator"))
    audit(db, user.id, "project.create", p.id)
    return project_out(p, db, user.role)


@router.get("/projects/{project_id}")
def get_project(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    return project_out(a.project, db, a.role)


@router.patch("/projects/{project_id}")
def patch_project(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    p = a.project
    for k in ("name", "source_lang", "dub_lang", "subtitle_langs", "glossary", "pronunciations", "non_speech_rules"):
        if k in body:
            setattr(p, k, body[k])
    if "mode" in body:
        if body["mode"] not in MODES:
            raise ApiError(400, "Mode must be ai_only, ai_plus_linguist or full_linguist.", "bad_mode")
        p.mode = body["mode"]
    if "settings" in body:
        old = dict(p.settings or {})
        p.settings = {**old, **body["settings"]}
        if old.get("tts_model") != p.settings.get("tts_model"):  # provider/model change: only voice generation onward repeats
            db.query(Segment).filter_by(project_id=p.id).update({"audio_stale": True})
    audit(db, a.user.id, "project.update", p.id)
    return project_out(p, db, a.role)


@router.delete("/projects/{project_id}")
def delete_project(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    busy = db.query(Job).filter(Job.project_id == a.project.id, Job.status.in_(["queued", "running"])).first()
    if busy:
        raise ApiError(409, "Cancel the running job before deleting this project.", "busy")
    # clones and their samples go with the project
    for v in db.query(Voice).filter_by(project_id=a.project.id, source="clone").all():
        from app.api.voices import destroy_clone

        destroy_clone(db, v, a.user.id)
    get_storage().delete_prefix(f"p/{a.project.id}")
    audit(db, a.user.id, "project.delete", a.project.id)
    db.delete(a.project)
    return {"ok": True}


# ---- resumable upload ----------------------------------------------------------------------
class UploadInit(BaseModel):
    name: str
    size: int = Field(gt=0)


@router.post("/projects/{project_id}/upload", dependencies=[Depends(rate_limit("upload", 20))])
def upload_init(body: UploadInit, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    cfg = get_settings()
    if body.size > cfg.max_upload_bytes:
        raise ApiError(413, f"That file is larger than the {cfg.max_upload_bytes // 1024**3} GB limit.", "too_large")
    if not free_disk_ok(body.size * 3):
        raise ApiError(507, "The server does not have enough free disk space for this file. Please contact an administrator.", "disk_full")
    key = f"p/{a.project.id}/media/{random_name('.media')}"
    st = get_storage()
    st.ensure_parent(key)
    st.path(key).write_bytes(b"")
    asset = MediaAsset(project_id=a.project.id, storage_key=key, original_name=Path(body.name).name[:200], size=body.size)
    db.add(asset)
    db.flush()
    return {"asset_id": asset.id, "chunk_size": cfg.upload_chunk_bytes, "received": 0}


@router.get("/projects/{project_id}/upload/{asset_id}")
def upload_status(asset_id: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    m = db.get(MediaAsset, asset_id)
    if not m or m.project_id != a.project.id:
        raise ApiError(404, "That upload was not found.", "not_found")
    return {"asset_id": m.id, "received": m.received, "size": m.size, "status": m.status}


@router.put("/projects/{project_id}/upload/{asset_id}")
async def upload_chunk(asset_id: str, request: Request, upload_offset: int = Header(..., alias="Upload-Offset"),
                       a: Access = Depends(get_access)):
    a.require_manage()
    cfg = get_settings()
    db = SessionLocal()
    try:
        m = db.get(MediaAsset, asset_id)
        if not m or m.project_id != a.project.id or m.status != "uploading":
            raise ApiError(404, "That upload was not found or is already finished.", "not_found")
        if upload_offset != m.received:
            raise ApiError(409, f"The server has {m.received} bytes; resume from there.", "offset_mismatch")
        p = get_storage().path(m.storage_key)
        n = 0
        with open(p, "r+b") as f:
            f.seek(upload_offset)
            async for chunk in request.stream():
                n += len(chunk)
                if n > cfg.upload_chunk_bytes * 2 or upload_offset + n > m.size:
                    raise ApiError(413, "That chunk is larger than expected.", "too_large")
                f.write(chunk)
        m.received = upload_offset + n
        db.commit()
        return {"received": m.received, "size": m.size}
    finally:
        db.close()


@router.post("/projects/{project_id}/upload/{asset_id}/complete")
def upload_complete(asset_id: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    m = db.get(MediaAsset, asset_id)
    if not m or m.project_id != a.project.id:
        raise ApiError(404, "That upload was not found.", "not_found")
    if m.received != m.size:
        raise ApiError(409, f"Only {m.received} of {m.size} bytes arrived. Resume the upload.", "incomplete")
    try:
        info = ff.probe(get_storage().path(m.storage_key))
    except ff.FFError as e:
        m.status = "invalid"
        db.commit()
        raise ApiError(422, str(e), "invalid_media") from e
    m.status, m.probe = "ready", info
    a.project.media_asset_id = m.id
    a.project.duration_ms, a.project.fps = info["duration_ms"], info["fps"]
    a.project.settings = {**(a.project.settings or {}), "has_video": info["has_video"]}
    return project_out(a.project, db, a.role)


# ---- jobs ------------------------------------------------------------------------------------
class JobIn(BaseModel):
    from_step: str = "upload"
    force: bool = False
    ai_draft: bool = False


@router.post("/projects/{project_id}/jobs", dependencies=[Depends(rate_limit("jobs", 20))])
def start_job(body: JobIn, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    if body.from_step not in ORDER:
        raise ApiError(400, "That step does not exist.", "bad_step")
    if not a.project.media_asset_id:
        raise ApiError(400, "Upload a video or audio file before starting.", "no_media")
    if not free_disk_ok():
        raise ApiError(507, "The server is low on disk space. Free some space and try again.", "disk_full")
    j = get_queue().enqueue(db, a.project.id, {"from_step": body.from_step, "force": body.force or body.from_step != "upload",
                                                "ai_draft": body.ai_draft}, a.user.id)
    audit(db, a.user.id, "job.start", a.project.id, j.id, from_step=body.from_step)
    return {"job_id": j.id}


@router.get("/projects/{project_id}/jobs")
def list_jobs(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    jobs = db.query(Job).filter_by(project_id=a.project.id).order_by(Job.created_at.desc()).limit(20).all()
    return {"items": [{"id": j.id, "kind": j.kind, "status": j.status, "step": j.current_step, "error": j.error,
                       "created_at": j.created_at.isoformat()} for j in jobs]}


@router.get("/projects/{project_id}/steps")
def steps(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    j = db.query(Job).filter_by(project_id=a.project.id, kind="pipeline").order_by(Job.created_at.desc()).first()
    rows = {s.step: s for s in db.query(JobStep).filter_by(job_id=j.id)} if j else {}
    out = []
    for i, name in enumerate(ORDER):
        s = rows.get(name)
        out.append({"index": i + 1, "step": name, "label": LABELS[name], "status": s.status if s else "pending",
                    "progress": s.progress if s else 0, "message": s.message if s else ""})
    return {"job": {"id": j.id, "status": j.status, "error": j.error} if j else None, "steps": out, "state": a.project.state}


@router.post("/projects/{project_id}/jobs/{job_id}/cancel")
def cancel_job(job_id: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    j = db.get(Job, job_id)
    if not j or j.project_id != a.project.id:
        raise ApiError(404, "That job was not found.", "not_found")
    get_queue().cancel(db, job_id)
    audit(db, a.user.id, "job.cancel", a.project.id, job_id)
    return {"ok": True}


@router.get("/projects/{project_id}/events/poll")
def events_poll(after: int = 0, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    q = db.query(JobEvent).filter(JobEvent.project_id == a.project.id, JobEvent.id > after).order_by(JobEvent.id).limit(200)
    return {"events": [{"id": e.id, "type": e.type, "data": e.data} for e in q]}


@router.get("/projects/{project_id}/events")
async def events_sse(project_id: str, request: Request, a: Access = Depends(get_access), last_event_id: int | None = Header(None, alias="Last-Event-ID")):
    import asyncio

    from starlette.concurrency import run_in_threadpool

    pid = a.project.id

    def fetch(after: int):
        s = SessionLocal()
        try:
            rows = s.query(JobEvent).filter(JobEvent.project_id == pid, JobEvent.id > after).order_by(JobEvent.id).limit(100).all()
            return [(e.id, e.type, e.data) for e in rows]
        finally:
            s.close()

    def latest() -> int:
        s = SessionLocal()
        try:
            return int(s.query(func.max(JobEvent.id)).filter_by(project_id=pid).scalar() or 0)
        finally:
            s.close()

    async def gen():
        last = last_event_id if last_event_id is not None else await run_in_threadpool(latest)
        yield "retry: 2000\n\n"
        idle = 0
        while not await request.is_disconnected():
            rows = await run_in_threadpool(fetch, last)
            for eid, typ, data in rows:
                last = eid
                yield f"id: {eid}\nevent: {typ}\ndata: {json.dumps(data)}\n\n"
            idle = 0 if rows else idle + 1
            if idle and idle % 20 == 0:
                yield ": keepalive\n\n"
            await asyncio.sleep(0.6)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- members / assignments -------------------------------------------------------------------
@router.get("/projects/{project_id}/members")
def members(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    rows = db.query(ProjectMember, User).join(User, User.id == ProjectMember.user_id).filter(ProjectMember.project_id == a.project.id).all()
    out = []
    for m, u in rows:
        total = db.query(func.count(Segment.id)).filter_by(project_id=a.project.id, assigned_to=u.id).scalar() or 0
        done = db.query(func.count(Segment.id)).filter(Segment.project_id == a.project.id, Segment.assigned_to == u.id,
                                                       Segment.status.in_(["approved", "audio_rendered"])).scalar() or 0
        out.append({"user_id": u.id, "email": u.email, "name": u.name, "role": m.role, "scope": m.scope, "assigned": total, "approved": done})
    return {"items": out}


class MemberIn(BaseModel):
    user_id: str
    role: str = "linguist"
    scope: dict = {"all": True}  # {all}|{speaker_ids}|{start_ms,end_ms}


@router.post("/projects/{project_id}/members")
def add_member(body: MemberIn, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    u = db.get(User, body.user_id)
    if not u:
        raise ApiError(404, "That user was not found.", "not_found")
    if body.role not in ("coordinator", "linguist", "viewer"):
        raise ApiError(400, "Role must be coordinator, linguist or viewer.", "bad_role")
    m = db.query(ProjectMember).filter_by(project_id=a.project.id, user_id=u.id).one_or_none()
    if not m:
        m = ProjectMember(project_id=a.project.id, user_id=u.id)
        db.add(m)
    m.role, m.scope = body.role, body.scope
    # mark the assignment on the lines themselves so the linguist queue is a plain indexed query
    q = db.query(Segment).filter_by(project_id=a.project.id)
    sc = body.scope
    if sc.get("speaker_ids"):
        q = q.filter(Segment.speaker_id.in_(sc["speaker_ids"]))
    elif "start_ms" in sc:
        q = q.filter(Segment.start_ms >= sc["start_ms"], Segment.start_ms <= sc.get("end_ms", 10**12))
    if body.role == "linguist":
        q.update({"assigned_to": u.id}, synchronize_session=False)
    notify(db, u.id, f"You were assigned to the project '{a.project.name}'.", a.project.id)
    audit(db, a.user.id, "member.assign", a.project.id, u.id, role=body.role, scope=sc)
    return {"ok": True}


@router.delete("/projects/{project_id}/members/{user_id}")
def remove_member(user_id: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    db.query(ProjectMember).filter_by(project_id=a.project.id, user_id=user_id).delete()
    db.query(Segment).filter_by(project_id=a.project.id, assigned_to=user_id).update({"assigned_to": None})
    return {"ok": True}


# ---- speakers --------------------------------------------------------------------------------
def speaker_out(s: Speaker, db: Session) -> dict:
    v = db.get(Voice, s.voice_id) if s.voice_id else None
    return {"id": s.id, "label": s.label, "name": s.name, "gender": s.gender, "age": s.age, "notes": s.notes, "color": s.color,
            "voice_id": s.voice_id, "voice": {"id": v.id, "name": v.name, "provider": v.provider, "source": v.source} if v else None,
            "voice_locked": s.voice_locked, "settings": s.settings, "voice_match": (s.settings or {}).get("voice_match"),
            "profile": (s.settings or {}).get("profile"),
            "retranslate_needed": bool((s.settings or {}).get("translated_with") and (s.settings or {})["translated_with"].get("gender", "") != (s.gender or "")),
            "consent": bool(v and v.consent_id) if v else None}


@router.get("/projects/{project_id}/speakers")
def speakers(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    return {"items": [speaker_out(s, db) for s in db.query(Speaker).filter_by(project_id=a.project.id).order_by(Speaker.label)]}


@router.patch("/projects/{project_id}/speakers/{sid}")
def patch_speaker(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    s = db.get(Speaker, sid)
    if not s or s.project_id != a.project.id:
        raise ApiError(404, "That speaker was not found.", "not_found")
    for k in ("name", "gender", "age", "notes", "color", "settings", "voice_locked"):
        if k in body:
            setattr(s, k, body[k])
    if "gender" in body or "age" in body:  # the user knows best: this is final and never needs confirming again
        s.settings = {**(s.settings or {}), "profile": {"confidence": 1.0, "evidence": "set by you", "source": "manual", "needs_confirmation": False}}
    if "voice_id" in body and body["voice_id"] != s.voice_id:
        if s.voice_locked and not body.get("unlock"):
            raise ApiError(409, "This speaker's voice is locked. Unlock it first.", "voice_locked")
        v = vsvc.require_voice(db, body["voice_id"])
        vsvc.ensure_in_account(db, v, a.user.id)
        s.voice_id = v.id
        db.query(Segment).filter_by(speaker_id=s.id, voice_override_id=None).update({"audio_stale": True})
        audit(db, a.user.id, "speaker.voice", a.project.id, s.id, voice=v.id)
    return speaker_out(s, db)


@router.post("/projects/{project_id}/speakers/{sid}/retranslate")
def retranslate_speaker(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Write this speaker's lines again, now that their gender is right. Their current Hindi text is replaced."""
    a.require_manage()
    s = db.get(Speaker, sid)
    if not s or s.project_id != a.project.id:
        raise ApiError(404, "That speaker was not found.", "not_found")
    n = db.query(Segment).filter_by(speaker_id=s.id, kind="dialogue").update(
        {"translation": "", "status": "draft", "status_reason": "", "audio_stale": True, "active_audio_id": None}, synchronize_session=False)
    if not n:
        raise ApiError(422, "This speaker has no lines to translate.", "no_lines")
    audit(db, a.user.id, "speaker.retranslate", a.project.id, s.id, lines=n)
    db.flush()
    j = get_queue().enqueue(db, a.project.id, {"from_step": "translate", "force": True}, a.user.id)
    return {"job_id": j.id, "lines": n}


@router.post("/projects/{project_id}/speakers/auto-voices")
def auto_voices(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Cast every speaker with the best-fitting voice (gender, age, accent, tone; no two speakers share a voice).
    dry_run=true only shows the choice. include_library also searches the voice library (a chosen voice is then added to the account)."""
    a.require_manage()
    from app.services import voice_match as vmatch

    speakers = db.query(Speaker).filter_by(project_id=a.project.id).order_by(Speaker.label).all()
    if body.get("speaker_ids"):
        speakers = [s for s in speakers if s.id in body["speaker_ids"]]
    include_library = bool(body.get("include_library", vmatch.wants_library(a.project)))
    if body.get("redetect") and not body.get("dry_run"):  # listen to each speaker again before casting
        from app.pipeline.steps_media import _load_transcript, describe_speaker, store_profile

        tr = _load_transcript(db, a.project.id)
        for s in speakers:
            if (s.settings or {}).get("profile", {}).get("source") == "manual":
                continue  # the user set this one by hand: never overwrite it
            try:
                prof = describe_speaker(a.project, tr, s.label)
                if prof.gender or prof.age or prof.tone:
                    store_profile(s, prof)
            except Exception as exc:  # noqa: BLE001  one speaker that cannot be re-judged keeps what is known and never blocks the casting
                log.warning("could not re-judge %s: %s", s.label, exc)
        db.flush()
    library_found = vmatch.search_library(db, a.project, speakers) if include_library else 0
    res = vmatch.auto_assign(db, a.project, speakers, include_library=include_library, reset_lines=bool(body.get("reset_lines")),
                             dry_run=bool(body.get("dry_run")))
    if not body.get("dry_run"):
        audit(db, a.user.id, "speaker.auto_voices", a.project.id, None, count=len(res))
        db.flush()
    return {"items": res, "dry_run": bool(body.get("dry_run")), "library_found": library_found,
            "stale": db.query(Segment).filter_by(project_id=a.project.id, audio_stale=True).count()}


@router.post("/projects/{project_id}/speakers/merge")
def merge_speakers(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    keep, drop = db.get(Speaker, body.get("keep")), db.get(Speaker, body.get("drop"))
    if not keep or not drop or keep.project_id != a.project.id or drop.project_id != a.project.id or keep.id == drop.id:
        raise ApiError(400, "Choose two different speakers from this project.", "bad_request")
    db.query(Segment).filter_by(speaker_id=drop.id).update({"speaker_id": keep.id, "audio_stale": True})
    from app.models import Track

    kt = db.query(Track).filter_by(project_id=a.project.id, name=keep.name, type="main_character").first()
    dt = db.query(Track).filter_by(project_id=a.project.id, name=drop.name, type="main_character").first()
    if kt and dt:
        db.query(Segment).filter_by(track_id=dt.id).update({"track_id": kt.id})
        db.delete(dt)
    db.delete(drop)
    return {"ok": True}


@router.post("/projects/{project_id}/speakers/split")
def split_speaker(body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    src = db.get(Speaker, body.get("speaker_id"))
    ids = body.get("segment_ids") or []
    if not src or src.project_id != a.project.id or not ids:
        raise ApiError(400, "Pick a speaker and at least one line to move.", "bad_request")
    n = db.query(Speaker).filter_by(project_id=a.project.id).count()
    new = Speaker(project_id=a.project.id, label=f"speaker_{n}", name=f"Speaker {n + 1}", gender=src.gender, age=src.age, voice_id=src.voice_id,
                  color="#" + format(0x5b6cff ^ (n * 0x1f3a5), "06x")[-6:])
    db.add(new)
    db.flush()
    from app.models import Track

    t = Track(project_id=a.project.id, name=new.name, type="main_character", color=new.color, order=n)
    db.add(t)
    db.flush()
    db.query(Segment).filter(Segment.project_id == a.project.id, Segment.id.in_(ids)).update(
        {"speaker_id": new.id, "track_id": t.id}, synchronize_session=False)
    return speaker_out(new, db)


_ = (forbidden, shutil, sign_url)
