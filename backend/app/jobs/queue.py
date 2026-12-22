"""Durable DB-backed job queue behind a small interface (swap for Redis/Celery later).

Leases + heartbeats give at-least-once delivery; steps are idempotent so a re-run after a crash is safe.
"""
from __future__ import annotations

import os
import socket
from datetime import timedelta
from typing import Protocol

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import conflict
from app.models import Job
from app.models.core import now

STALE_AFTER_S = 180  # a lease that ran out this long ago and was not taken over: nobody is running the job


class JobQueue(Protocol):
    def enqueue(self, db: Session, project_id: str, payload: dict, user_id: str | None, kind: str = "pipeline") -> Job: ...
    def claim(self, worker_id: str) -> str | None: ...
    def heartbeat(self, job_id: str, worker_id: str) -> None: ...
    def finish(self, job_id: str, status: str, error: str = "") -> None: ...
    def cancel(self, db: Session, job_id: str) -> None: ...


def _owner_is_dead(owner: str | None) -> bool:
    """A lease owner is "host-pid-xxxx" (see jobs/worker.py). True when it ran on THIS computer and that process is gone,
    for example after the backend was closed or restarted. Owners on other computers are never judged."""
    try:
        host, pid, _ = (owner or "").rsplit("-", 2)
        if host != socket.gethostname():
            return False
        if int(pid) == os.getpid():
            return False
        os.kill(int(pid), 0)
        return False
    except ProcessLookupError:
        return True
    except (ValueError, PermissionError, OSError):
        return False


class DbJobQueue:
    def recover_orphans(self, db=None, project_id: str | None = None) -> int:
        """Jobs left "running" by a worker that no longer exists (backend closed or restarted mid-job) are handed back at
        once: the lease is ended so a live worker picks the job up again (steps are idempotent, nothing is lost). A job
        whose lease ran out long ago with nobody taking it over is marked stopped, so it cannot block the project for ever.
        Returns how many jobs were touched. Never raises."""
        from app.db.base import session_scope

        def work(s) -> int:
            t, n = now(), 0
            q = s.query(Job).filter(Job.status == "running")
            if project_id:
                q = q.filter(Job.project_id == project_id)
            for j in q:
                dead = _owner_is_dead(j.lease_owner)
                lapsed = j.lease_expires is not None and j.lease_expires < t
                if dead and not lapsed:
                    j.lease_expires = t - timedelta(seconds=1)
                    n += 1
                elif lapsed and (t - j.lease_expires).total_seconds() > STALE_AFTER_S:
                    j.status, j.finished_at, j.lease_owner = "dead", t, None
                    j.error = j.error or "Stopped: the program was closed while this was running. Nothing was lost; start it again."
                    n += 1
            return n

        try:
            if db is not None:
                n = work(db)
                db.flush()
                return n
            with session_scope() as s:
                return work(s)
        except Exception:  # noqa: BLE001  housekeeping must never break the queue
            return 0

    def enqueue(self, db, project_id, payload, user_id, kind="pipeline") -> Job:
        self.recover_orphans(db, project_id)
        busy = db.query(Job).filter(Job.project_id == project_id, Job.kind == "pipeline", Job.status.in_(["queued", "running"])).first()
        if busy and kind == "pipeline":
            raise conflict("This project is already processing. Wait for it to finish or cancel it (the progress bar at the top of the studio shows what is running).", "already_running")
        if kind == "regen":  # lines asked for one after another join the job that is still waiting: one mix, not one per click
            waiting = (db.query(Job).filter(Job.project_id == project_id, Job.kind == "regen", Job.status == "queued")
                       .order_by(Job.created_at.desc()).first())
            old = dict(waiting.payload or {}) if waiting else {}
            if waiting and old.get("only_steps") == payload.get("only_steps") and bool(old.get("segment_ids")) == bool(payload.get("segment_ids")):
                if payload.get("segment_ids"):
                    old["segment_ids"] = sorted(set(old["segment_ids"]) | set(payload["segment_ids"]))
                waiting.payload = old
                db.flush()
                return waiting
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
            lapsed = j.lease_expires is not None and j.lease_expires < now()
            if j.status == "queued" or lapsed or _owner_is_dead(j.lease_owner):
                # nothing is running it (never started, or its worker is gone): end it now, nobody is left to notice the request
                j.status, j.finished_at, j.lease_owner = "cancelled", now(), None


_q = DbJobQueue()


def get_queue() -> JobQueue:
    return _q
