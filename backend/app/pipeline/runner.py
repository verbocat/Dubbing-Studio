"""Pipeline runner: 14 idempotent, checkpointed steps. Re-run from any step; unchanged steps are skipped."""
from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone

from app.audio.ff import FFError
from app.connectors.base import BudgetExceeded, PermanentError, content_hash
from app.core.brand import scrub
from app.core.errors import ApiError
from app.db.base import bound_session, session_scope
from app.models import Artifact, Job, JobStep, MediaAsset, Project
from app.models.core import now
from app.pipeline import steps_audio, steps_export, steps_media, steps_text
from app.pipeline.context import Cancelled, Ctx, Pause, put_artifact
from app.services.common import emit

log = logging.getLogger("pipeline")


def _upload_hash(db, c):
    p = db.get(Project, c.project_id)
    a = db.get(MediaAsset, p.media_asset_id) if p.media_asset_id else None
    if not a or a.status != "ready":
        raise ApiError(400, "Upload a video or audio file before starting.", "no_media")
    return content_hash("upload", a.storage_key, a.size)


# name, hash fn, run fn, chained
STEPS = [
    ("upload", _upload_hash, lambda db, c: {"ok": True}, True),
    ("extract", steps_media.h_extract, steps_media.run_extract, True),
    ("separate", steps_media.h_separate, steps_media.run_separate, True),
    ("transcribe", steps_media.h_transcribe, steps_media.run_transcribe, True),
    ("speakers", steps_media.h_speakers, steps_media.run_speakers, True),
    ("segment", steps_media.h_segment, steps_media.run_segment, True),
    ("translate", steps_text.h_translate, steps_text.run_translate, True),
    ("fit_text", steps_text.h_fit_text, steps_text.run_fit_text, True),
    ("review", steps_text.h_review, steps_text.run_review, False),
    ("voice", steps_audio.h_voice, lambda db, c: steps_audio.run_voice(db, c, draft=bool(c.payload.get("draft"))), False),
    ("fit_audio", steps_audio.h_fit_audio, lambda db, c: steps_audio.run_fit_audio(db, c, draft=bool(c.payload.get("draft"))), False),
    ("mix", steps_audio.h_mix, steps_audio.run_mix, False),
    ("qc_export", steps_export.h_qc_export, steps_export.run_qc_export, False),
    ("download", steps_export.h_download, steps_export.run_download, False),
]
ORDER = [s[0] for s in STEPS]
LABELS = {"upload": "Upload", "extract": "Extract audio", "separate": "Separate voice and background", "transcribe": "Transcribe",
          "speakers": "Detect speakers", "segment": "Segment", "translate": "Translate and analyse delivery", "fit_text": "Timing fit (text)",
          "review": "Review and approval", "voice": "Generate voices", "fit_audio": "Fit check (audio)", "mix": "Mix",
          "qc_export": "QC and export", "download": "Download"}


def _marker(db, pid: str, step: str) -> Artifact | None:
    return db.query(Artifact).filter_by(project_id=pid, name=f"__done__:{step}").first()


def _set_step(job_id: str, project_id: str, step: str, status: str, msg: str = "", progress: float | None = None) -> None:
    with session_scope() as s:
        st = s.query(JobStep).filter_by(job_id=job_id, step=step).one_or_none()
        if not st:
            st = JobStep(job_id=job_id, project_id=project_id, step=step)
            s.add(st)
        st.status = status
        if msg or status in ("done", "failed"):
            st.message = msg
        if progress is not None:
            st.progress = progress
        if status == "running":
            st.started_at = now()
        if status in ("done", "skipped", "failed"):
            st.finished_at = now()
        j = s.get(Job, job_id)
        if j:
            j.current_step = step
        emit(s, project_id, job_id, "step", step=step, status=status, message=scrub(msg) if msg else msg)


def friendly(e: Exception) -> str:
    if isinstance(e, (ApiError, PermanentError, FFError)):
        return str(e)
    return f"Something went wrong while processing ({type(e).__name__}). The step can be re-run; details are in the server log."


def run_job(job_id: str) -> str:
    """Execute a job. Returns final status: done | paused | cancelled | failed | retry."""
    with session_scope() as s:
        j = s.get(Job, job_id)
        pid, payload, kind = j.project_id, dict(j.payload or {}), j.kind
        s.query(JobStep).filter_by(job_id=job_id).delete()
        for name in ORDER:
            s.add(JobStep(job_id=job_id, project_id=pid, step=name))
        p = s.get(Project, pid)
        if kind == "pipeline":
            p.state = "processing"
        emit(s, pid, job_id, "job", status="running")
    c = Ctx(project_id=pid, job_id=job_id, payload=payload)
    from_step = payload.get("from_step") or "upload"
    if from_step not in ORDER:
        from_step = "upload"
    start = ORDER.index(from_step)
    only = payload.get("only_steps")  # e.g. regen: ["voice", "fit_audio"]
    force_from = bool(payload.get("force", from_step != "upload"))
    try:
        # invalidate markers of the chosen step and everything after it
        if force_from and kind == "pipeline":
            with session_scope() as s:
                for name in ORDER[start:]:
                    m = _marker(s, pid, name)
                    if m:
                        s.delete(m)
        # chain hash continues from the step just before `start`
        with session_scope() as s:
            if start > 0:
                prev = [n for n in ORDER[:start] if STEPS[ORDER.index(n)][3]]
                m = _marker(s, pid, prev[-1]) if prev else None
                if prev and not m:
                    raise ApiError(400, f"Run the '{LABELS[prev[-1]]}' step first.", "missing_upstream")
                c.chain = m.hash if m else ""
        for name, hfn, rfn, chained in STEPS:
            idx = ORDER.index(name)
            if idx < start or (only and name not in only):
                _set_step(job_id, pid, name, "skipped", "not part of this run" if only else "kept from earlier run")
                continue
            c.step = name
            c.check()
            with bound_session() as db:
                h = hfn(db, c)
                m = _marker(db, pid, name)
                if m and m.hash == h and not (kind != "pipeline"):
                    if chained:
                        c.chain = h
                    _set_step(job_id, pid, name, "skipped", "unchanged since last run", 1.0)
                    continue
            _set_step(job_id, pid, name, "running", "", 0.0)
            pause = None
            with bound_session() as db:  # a Pause is a clean stop: keep (commit) everything the step did
                try:
                    info = rfn(db, c) or {}
                    if kind == "pipeline":
                        put_artifact(db, pid, name, f"__done__:{name}", "", h, info if isinstance(info, dict) else {})
                except Pause as pz:
                    pause = pz
            if pause:
                with session_scope() as s:
                    s.get(Project, pid).state = pause.state
                    emit(s, pid, job_id, "paused", step=name, reason=pause.reason)
                _set_step(job_id, pid, name, "done", pause.reason, 1.0)
                return "paused"
            if chained:
                c.chain = h
            _set_step(job_id, pid, name, "done", "", 1.0)
        with session_scope() as s:
            emit(s, pid, job_id, "job", status="done")
        return "done"
    except Cancelled:
        _set_step(job_id, pid, c.step or "upload", "failed", "cancelled by user")
        with session_scope() as s:
            p = s.get(Project, pid)
            if p.state == "processing":
                p.state = "created" if not ORDER else "cancelled"
        return "cancelled"
    except BudgetExceeded as e:
        _fail(job_id, pid, c.step, str(e))
        return "failed"
    except Exception as e:  # noqa: BLE001
        log.error("job %s failed in %s: %s", job_id, c.step, traceback.format_exc())
        msg = friendly(e)
        _fail(job_id, pid, c.step, msg)
        return "failed" if isinstance(e, (ApiError, PermanentError, FFError)) else "retry"


def _fail(job_id: str, pid: str, step: str, msg: str) -> None:
    msg = scrub(msg)  # users see this; the full error with service names is in the log above
    _set_step(job_id, pid, step or "upload", "failed", msg)
    with session_scope() as s:
        p = s.get(Project, pid)
        if p.state == "processing":
            p.state = "failed"
        j = s.get(Job, job_id)
        j.error = msg
        emit(s, pid, job_id, "error", step=step, message=msg)


_ = (datetime, timezone)
