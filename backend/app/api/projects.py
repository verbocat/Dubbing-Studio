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
from app.core.brand import scrub
from app.core.config import get_settings
from app.core.errors import ApiError, forbidden
from app.core.ids import random_name
from app.core.text import glossary_pairs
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
    SegmentAudio,
    Speaker,
    User,
    Voice,
)
from app.models.core import now
from app.pipeline.runner import LABELS, ORDER
from app.services import voices as vsvc
from app.services.common import audit, notify
from app.services.languages import AUTO, can_transcribe, can_voice, name_of, normalize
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


def _glossary(rows: list) -> list[dict]:
    """Store each term with both key styles: the form sends source/target, the translators and QC read src/dst."""
    return [{"source": s, "target": d, "src": s, "dst": d} for s, d in glossary_pairs(rows)]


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
            "job": {"id": last.id, "status": last.status, "step": last.current_step, "error": scrub(last.error)} if last else None,
            "created_at": p.created_at.isoformat(), "updated_at": p.updated_at.isoformat()}


def _check_languages(src: str, dub: str) -> None:
    """A dub language the voice service cannot speak, or a video language the transcription service cannot hear,
    is refused up front with a plain reason, instead of failing halfway through the pipeline."""
    if dub and dub != AUTO and not can_voice(dub):
        raise ApiError(400, f"Dubbing Studio cannot speak {name_of(dub)} yet, so it cannot be the dub language. "
                            "You can still add it as a subtitle language.", "dub_language_unsupported")
    if src and src != AUTO and not can_transcribe(src):
        raise ApiError(400, f"Dubbing Studio cannot listen to {name_of(src)} speech yet, so it cannot be the language "
                            "spoken in the video. You can still add it as a subtitle language.", "source_language_unsupported")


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
    src = AUTO if (body.source_lang or "").strip().lower() == AUTO else normalize(body.source_lang)
    dub = normalize(body.dub_lang)
    if not src or not dub or dub == AUTO:
        raise ApiError(400, "Choose the language spoken in the video and the language of the dub.", "bad_language")
    if src == dub:
        raise ApiError(400, "The dub language must be different from the language spoken in the video.", "same_language")
    _check_languages(src, dub)
    subs = list(dict.fromkeys(normalize(x) for x in body.subtitle_langs if normalize(x) and normalize(x) not in (src, dub, AUTO)))
    settings = {"qc_profile": "web", **body.settings}
    if src == AUTO:
        settings["auto_source"] = True
    p = Project(name=body.name.strip(), owner_id=user.id, mode=body.mode, source_lang=src, dub_lang=dub,
                subtitle_langs=subs, glossary=_glossary(body.glossary), settings=settings)
    db.add(p)
    db.flush()
    get_storage().place_project(p.id, p.name)  # its folder on disk is named after the project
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
            val = body[k]
            if k in ("source_lang", "dub_lang"):
                val = normalize(val) if val != AUTO else val
            elif k == "subtitle_langs":
                val = list(dict.fromkeys(normalize(x) for x in (val or []) if normalize(x)))
            elif k == "glossary":
                val = _glossary(val or [])
            setattr(p, k, val)
    if p.source_lang == p.dub_lang:
        raise ApiError(400, "The dub language must be different from the language spoken in the video.", "same_language")
    if "dub_lang" in body or "source_lang" in body:
        _check_languages(p.source_lang if "source_lang" in body else "", p.dub_lang if "dub_lang" in body else "")
    p.subtitle_langs = [x for x in (p.subtitle_langs or []) if x not in (p.source_lang, p.dub_lang)]
    if "mode" in body:
        if body["mode"] not in MODES:
            raise ApiError(400, "Mode must be ai_only, ai_plus_linguist or full_linguist.", "bad_mode")
        p.mode = body["mode"]
    if "settings" in body:
        old = dict(p.settings or {})
        p.settings = {**old, **body["settings"]}
        if old.get("tts_model") != p.settings.get("tts_model"):  # provider/model change: only voice generation onward repeats
            db.query(Segment).filter_by(project_id=p.id).update({"audio_stale": True})
    if "name" in body:
        _rename_folder(db, p)
    audit(db, a.user.id, "project.update", p.id)
    return project_out(p, db, a.role)


def _rename_folder(db: Session, p: Project) -> None:
    """Follow a project rename on disk. Skipped while a job runs (it is reading/writing those files) or when Windows
    holds a file open; the old folder then stays and keeps working, and the next rename (or the folder migration
    command) tries again."""
    if db.query(Job).filter(Job.project_id == p.id, Job.status.in_(["queued", "running"])).first():
        return
    try:
        get_storage().place_project(p.id, p.name)
    except Exception as e:  # noqa: BLE001  a folder name must never block saving the project
        log.warning("project %s: folder not renamed: %s", p.id, e)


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
    audit(db, a.user.id, "project.delete", a.project.id, project_name=a.project.name, name=f"Project: {a.project.name}")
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
    return {"items": [{"id": j.id, "kind": j.kind, "status": j.status, "step": j.current_step, "error": scrub(j.error),
                       "created_at": j.created_at.isoformat()} for j in jobs]}


_RUN_LABELS = {"mix": "Re-mixing the final audio", "qc_export": "Updating the export files", "download": "Updating the export files",
               "voice": "Generating voice", "fit_audio": "Generating voice", "upload": "Processing the whole project"}


def _plain_job(db: Session, j: Job) -> dict:
    """What a running job is doing, in plain words, for the studio's progress bar."""
    rows = {s.step: s for s in db.query(JobStep).filter_by(job_id=j.id)}
    todo = [s for s in rows.values() if s.status != "skipped"]
    pct = (sum(1.0 if s.status == "done" else (s.progress or 0.0) if s.status == "running" else 0.0 for s in todo) / len(todo)) if todo else 0.0
    cur = next((s for s in todo if s.status == "running"), None)
    p = j.payload or {}
    if j.kind == "regen":
        title = "Regenerating voice lines"
    else:
        title = _RUN_LABELS.get(p.get("from_step") or "upload") or ("Processing from the " + LABELS.get(p.get("from_step"), "start").lower() + " step")
    t = now()
    return {"id": j.id, "kind": j.kind, "status": j.status, "title": title,
            "step": scrub(LABELS.get(cur.step, cur.step)) if cur else ("Waiting to start" if j.status == "queued" else ""),
            "message": scrub(cur.message) if cur and cur.message else "", "progress": round(min(1.0, pct), 3),
            "seconds": int((t - (j.created_at or t)).total_seconds()),
            "stalled": bool(j.status == "running" and j.lease_expires is not None and j.lease_expires < t),
            "cancelling": bool(j.cancel_requested), "steps_total": len(todo), "step_order": [n for n in ORDER if n in rows]}


@router.get("/projects/{project_id}/jobs/active")
def active_job(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """The job that keeps this project busy right now (null when none): shown in the studio with progress and Cancel."""
    get_queue().recover_orphans(db, a.project.id)
    j = (db.query(Job).filter(Job.project_id == a.project.id, Job.status.in_(["queued", "running"]))
         .order_by(Job.kind != "pipeline", Job.created_at).first())
    return {"job": _plain_job(db, j) if j else None}


@router.get("/projects/{project_id}/steps")
def steps(a: Access = Depends(get_access), db: Session = Depends(get_db)):
    j = db.query(Job).filter_by(project_id=a.project.id, kind="pipeline").order_by(Job.created_at.desc()).first()
    rows = {s.step: s for s in db.query(JobStep).filter_by(job_id=j.id)} if j else {}
    out = []
    for i, name in enumerate(ORDER):
        s = rows.get(name)
        out.append({"index": i + 1, "step": name, "label": LABELS[name], "status": s.status if s else "pending",
                    "progress": s.progress if s else 0, "message": scrub(s.message) if s else ""})
    return {"job": {"id": j.id, "status": j.status, "error": scrub(j.error)} if j else None, "steps": out, "state": a.project.state}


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
def _proposal_out(s: Speaker, db: Session) -> dict | None:
    """The voice "Pick best voices automatically" suggests for this speaker, not applied yet (None when there is none)."""
    p = (s.settings or {}).get("voice_proposal")
    v = db.get(Voice, p.get("voice_id")) if p and p.get("voice_id") else None
    if not v:
        return None
    same = v.id == s.voice_id
    return {"voice": {"id": v.id, "name": v.name, "provider": v.provider, "source": v.source, "in_account": v.in_account}, "score": p.get("score"),
            "reasons": p.get("reasons") or [], "same_as_current": same,
            # the voice is already the speaker's, but some lines still play older audio: "Use this voice" remakes just those
            "lines_need_audio": len(_lines_needing_audio(db, s)) if same else 0}


def speaker_out(s: Speaker, db: Session) -> dict:
    v = db.get(Voice, s.voice_id) if s.voice_id else None
    return {"id": s.id, "label": s.label, "name": s.name, "gender": s.gender, "age": s.age, "notes": s.notes, "color": s.color,
            "voice_id": s.voice_id, "voice": {"id": v.id, "name": v.name, "provider": v.provider, "source": v.source} if v else None,
            "voice_locked": s.voice_locked, "settings": s.settings, "voice_match": (s.settings or {}).get("voice_match"),
            "profile": (s.settings or {}).get("profile"), "voice_proposal": _proposal_out(s, db),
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
        old = (s.settings or {}).get("profile") or {}
        s.settings = {**(s.settings or {}), "profile": {**old, "confidence": 1.0, "evidence": "set by you", "source": "manual", "needs_confirmation": False,
                                                        "checks": []}}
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
    """Write this speaker's lines again, now that their gender is right. Their current dub text is replaced."""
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
    """Cast every speaker with the best-fitting voice (gender, age, profession, tone, native to the dub language; no two speakers
    share a voice). dry_run=true only shows the choice. include_library also searches the voice library (a chosen voice is then
    added to the account)."""
    from app.db.base import share_session

    with share_session(db):  # the outside calls made while casting log to this request's session (no SQLite lock wait)
        return _auto_voices(body, a, db)


def _auto_voices(body: dict, a: Access, db: Session) -> dict:
    a.require_manage()
    from app.pipeline.steps_media import deep_casting
    from app.services import voice_match as vmatch

    speakers = db.query(Speaker).filter_by(project_id=a.project.id).order_by(Speaker.label).all()
    if body.get("speaker_ids"):
        speakers = [s for s in speakers if s.id in body["speaker_ids"]]
    include_library = bool(body.get("include_library", vmatch.wants_library(a.project)))
    propose = bool(body.get("propose"))  # only suggest a voice per speaker; "Use this voice" applies it later
    if body.get("redetect") and (propose or not body.get("dry_run")):  # listen to each speaker again before casting
        from app.pipeline.steps_media import (
            _load_transcript,
            describe_content,
            describe_speakers,
            store_profile,
        )

        tr = _load_transcript(db, a.project.id)
        if not body.get("speaker_ids"):
            describe_content(a.project, tr)  # what kind of video this is (a children's cartoon, a lecture...): every voice must suit it
            db.flush()
        profiles = describe_speakers(a.project, tr, [s.label for s in speakers])  # all speakers at the same time
        for s in speakers:
            try:
                prof = profiles[s.label]
                old = (s.settings or {}).get("profile") or {}
                if old.get("source") == "manual":
                    # the user set gender and age by hand: keep them, refresh only the role and the wanted voice
                    keep = {k: getattr(prof, k) for k in ("profession", "voice_style", "casting_brief", "role", "source_voice") if getattr(prof, k)}
                    s.settings = {**(s.settings or {}), "profile": {**old, **keep}}
                    s.notes = prof.tone or s.notes
                elif prof.gender or prof.age or prof.tone:
                    store_profile(s, prof)
            except Exception as exc:  # noqa: BLE001  one speaker that cannot be re-judged keeps what is known and never blocks the casting
                log.warning("could not re-judge %s: %s", s.label, exc)
        from app.pipeline.steps_media import check_speakers

        check_speakers(a.project, tr, speakers)  # the profile against the speaker's own audio (free)
        db.flush()
    library_found = vmatch.search_library(db, a.project, speakers) if include_library else 0
    avoid: dict[str, set[str]] = {}
    if propose:
        for s in speakers:
            st = dict(s.settings or {})
            gone = list(st.get("voice_avoid") or [])
            if body.get("different"):
                # the user wants a different voice: the one they have and the one last suggested are not offered again
                for vid in (s.voice_id, (st.get("voice_proposal") or {}).get("voice_id")):
                    if vid and vid not in gone:
                        gone.append(vid)
                st["voice_avoid"] = gone[-20:]
                s.settings = st
            avoid[s.id] = set(gone)
    res = vmatch.auto_assign(db, a.project, speakers, include_library=include_library, reset_lines=bool(body.get("reset_lines")),
                             dry_run=bool(body.get("dry_run")) or propose, avoid=avoid,
                             deep=deep_casting(a.project) and not (body.get("dry_run") and not propose),
                             fresh_listen=bool(body.get("redetect")))
    if propose:  # nothing changes yet: each speaker keeps a suggestion that "Use this voice" applies
        by_id = {s.id: s for s in speakers}
        for r in res:
            s = by_id.get(r["id"])
            if s is None or not r.get("voice"):
                continue
            s.settings = {**(s.settings or {}), "voice_proposal": {"voice_id": r["voice"]["id"], "score": r.get("score"), "reasons": r.get("reasons") or []}}
        for s in speakers:  # no new voice found (every fitting voice was turned down): no stale suggestion is left behind
            if not any(r["id"] == s.id and r.get("voice") for r in res) and (s.settings or {}).get("voice_proposal"):
                s.settings = {k: v for k, v in s.settings.items() if k != "voice_proposal"}
        audit(db, a.user.id, "speaker.propose_voices", a.project.id, None, count=len(res))
        db.flush()
        res = [{**r, "speaker": speaker_out(by_id[r["id"]], db)} for r in res if r["id"] in by_id]
    elif not body.get("dry_run"):
        for s in speakers:  # a voice was just given: an older suggestion no longer applies
            if (s.settings or {}).get("voice_proposal"):
                s.settings = {k: v for k, v in s.settings.items() if k != "voice_proposal"}
        audit(db, a.user.id, "speaker.auto_voices", a.project.id, None, count=len(res))
        db.flush()
    return {"items": res, "dry_run": bool(body.get("dry_run")) or propose, "proposed": propose, "library_found": library_found,
            "stale": db.query(Segment).filter_by(project_id=a.project.id, audio_stale=True).count()}


def _speaker_lines(db: Session, a: Access, s: Speaker) -> list[Segment]:
    """The speaker's lines that have words to voice (and that this user may change)."""
    return [x for x in _voiced_lines(db, s) if a.segment_allowed(x)]


def _voiced_lines(db: Session, s: Speaker) -> list[Segment]:
    return db.query(Segment).filter(Segment.speaker_id == s.id, Segment.translation != "", Segment.kind != "effort_non_speech").all()


def _lines_needing_audio(db: Session, s: Speaker, lines: list[Segment] | None = None) -> list[Segment]:
    """Lines that do not yet play the speaker's own voice: audio out of date, none at all, or made with another voice."""
    lines = _voiced_lines(db, s) if lines is None else lines
    ids = [x.active_audio_id for x in lines if x.active_audio_id]
    made_with = {a.id: a.voice_id for a in db.query(SegmentAudio).filter(SegmentAudio.id.in_(ids)).all()} if ids else {}
    want = lambda x: x.voice_override_id or s.voice_id  # noqa: E731
    return [x for x in lines if x.audio_stale or not x.active_audio_id or made_with.get(x.active_audio_id) != want(x)]


@router.post("/projects/{project_id}/speakers/{sid}/apply-voice")
def apply_voice(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    """Give a speaker a voice (the one "Pick best voices automatically" suggested, or voice_id) for ALL their lines, and with
    regenerate make their audio again in one go. dry_run only says how many lines and roughly what it costs (nothing changes).
    Lines that had their own voice use the speaker's voice again."""
    a.require_manage()
    s = db.get(Speaker, sid)
    if not s or s.project_id != a.project.id:
        raise ApiError(404, "That speaker was not found.", "not_found")
    prop = (s.settings or {}).get("voice_proposal") or {}
    vid = body.get("voice_id") or prop.get("voice_id")
    if not vid:
        raise ApiError(422, "There is no suggested voice yet. Press 'Pick best voices automatically' first.", "no_proposal")
    v = vsvc.require_voice(db, vid)
    lines = _speaker_lines(db, a, s)
    if v.id == s.voice_id and not any(x.voice_override_id and x.voice_override_id != v.id for x in lines):
        lines = _lines_needing_audio(db, s, lines)  # the voice stays: only lines that do not play it yet are made again
    regenerate = bool(body.get("regenerate"))
    if body.get("dry_run"):
        from app.core.text import strip_tags

        chars = sum(len(strip_tags(x.translation)) for x in lines)
        try:
            per = float(registry.get("tts").cost_per_unit_usd or 0.0)
        except Exception:  # noqa: BLE001  no estimate is better than no answer
            per = 0.0
        return {"voice": {"id": v.id, "name": v.name, "in_account": v.in_account}, "lines": len(lines), "chars": chars,
                "est_usd": round(chars * per, 2), "same_as_current": v.id == s.voice_id}
    if s.voice_locked and v.id != s.voice_id and not body.get("unlock"):
        raise ApiError(409, "This speaker's voice is locked. Unlock it first.", "voice_locked")
    vsvc.ensure_in_account(db, v, a.user.id)
    changed = s.voice_id != v.id
    s.voice_id = v.id
    settings = dict(s.settings or {})
    if prop.get("voice_id") == v.id:  # the suggestion is now the voice: keep why it was chosen, drop the suggestion
        settings["voice_match"] = {"auto": True, "score": prop.get("score"), "reasons": prop.get("reasons") or [], "voice": v.name}
        settings.pop("voice_proposal", None)
    elif changed:
        settings["voice_match"] = {"auto": False, "reasons": [], "voice": v.name}
    s.settings = settings
    q = db.query(Segment).filter_by(speaker_id=s.id)
    q.filter(Segment.voice_override_id.isnot(None)).update({"voice_override_id": None, "audio_stale": True})
    if changed:
        q.update({"audio_stale": True})
    audit(db, a.user.id, "speaker.voice", a.project.id, s.id, voice=v.id, regenerate=regenerate)
    db.flush()
    job_id, count = None, 0
    if regenerate:
        from app.api.segments import _regen

        ids = [x.id for x in lines]
        if ids:
            job_id, count = _regen(db, a, ids), len(ids)
    return {"speaker": speaker_out(s, db), "count": count, "job_id": job_id, "changed": changed}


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
