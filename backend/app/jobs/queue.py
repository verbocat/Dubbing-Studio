"""Durable DB-backed job queue behind a small interface (swap for Redis/Celery later).

Leases + heartbeats give at-least-once delivery; steps are idempotent so a re-run after a crash is safe.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Protocol

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import conflict
from app.models import Job
from app.models.core import now


class JobQueue(Protocol):
    def enqueue(self, db: Session, project_id: str, payload: dict, user_id: str | None, kind: str = "pipeline") -> Job: ...
    def claim(self, worker_id: str) -> str | None: ...
    def heartbeat(self, job_id: str, worker_id: str) -> None: ...
    def finish(self, job_id: str, status: str, error: str = "") -> None: ...
    def cancel(self, db: Session, job_id: str) -> None: ...


class DbJobQueue:
    def enqueue(self, db, project_id, payload, user_id, kind="pipeline") -> Job:
        busy = db.query(Job).filter(Job.project_id == project_id, Job.kind == "pipeline", Job.status.in_(["queued", "running"])).first()
        if busy and kind == "pipeline":
            raise conflict("This project is already processing. Wait for it to finish or cancel it.", "already_running")
        j = Job(project_id=project_id, payload=payload, created_by=user_id, kind=kind)
        db.add(j)
        db.flush()
        return j

    def claim(self, worker_id: str) -> str | None:
        from app.db.base import session_scope

        with session_scope() as s:
            t = now()
            cands = s.query(Job.id, Job.project_id).filter(
                or_(and_(Job.status == "queued", Job.run_after <= t), and_(Job.status == "running", Job.lease_expires < t))
            ).order_by(Job.created_at).limit(10).all()
            for jid, pid in cands:
                # one running job per project at a time
                other = s.query(Job.id).filter(Job.project_id == pid, Job.status == "running", Job.id != jid, Job.lease_expires >= t).first()
                if other:
                    continue
                r = s.execute(update(Job).where(
                    Job.id == jid,
                    or_(Job.status == "queued", and_(Job.status == "running", Job.lease_expires < t)),
                ).values(status="running", lease_owner=worker_id, lease_expires=t + timedelta(seconds=get_settings().lease_s),
                         attempts=Job.attempts + 1))
                if r.rowcount == 1:
                    s.commit()
                    return jid
        return None

    def heartbeat(self, job_id: str, worker_id: str) -> None:
        from app.db.base import SessionLocal

        s = SessionLocal()
        try:
            s.execute(update(Job).where(Job.id == job_id, Job.lease_owner == worker_id).values(
                lease_expires=now() + timedelta(seconds=get_settings().lease_s)))
            s.commit()
        finally:
            s.close()

    def finish(self, job_id: str, status: str, error: str = "") -> None:
        from app.db.base import session_scope

        with session_scope() as s:
            j = s.get(Job, job_id)
            if not j:
                return
            if status == "retry":
                if j.attempts >= j.max_attempts:
                    j.status, j.error = "dead", error or j.error or "The job failed repeatedly."
                else:
                    j.status = "queued"
                    j.run_after = now() + timedelta(seconds=min(60, 2 ** j.attempts * 2))
                    j.lease_owner = None
                    return
            else:
                j.status = {"paused": "done"}.get(status, status)
            if error:
                j.error = error
            j.finished_at = now()
            j.lease_owner = None

    def cancel(self, db, job_id: str) -> None:
        j = db.get(Job, job_id)
        if j and j.status in ("queued", "running"):
            j.cancel_requested = True
            if j.status == "queued":
                j.status, j.finished_at = "cancelled", now()


_q = DbJobQueue()


def get_queue() -> JobQueue:
    return _q
