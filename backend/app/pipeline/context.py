from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.db.base import get_engine, session_scope
from app.models import Artifact, Job, JobStep
from app.services.common import emit


class Cancelled(Exception):
    pass


class Pause(Exception):
    """A step asks the job to stop cleanly and wait for a human (review sign-off)."""

    def __init__(self, reason: str, state: str = "in_review"):
        super().__init__(reason)
        self.reason, self.state = reason, state


@dataclass
class Ctx:
    project_id: str
    job_id: str
    payload: dict = field(default_factory=dict)
    step: str = ""
    chain: str = ""  # hash of everything upstream (cheap Merkle chain: inputs, not output bytes)
    _last: float = 0.0
    _cancel_checked: float = 0.0

    def cancelled(self) -> bool:
        if time.time() - self._cancel_checked < 0.4:
            return False
        self._cancel_checked = time.time()
        from sqlalchemy import select

        with get_engine().connect() as conn:  # independent read: sees the API's cancel flag immediately
            return bool(conn.execute(select(Job.cancel_requested).where(Job.id == self.job_id)).scalar())

    def check(self) -> None:
        if self.cancelled():
            raise Cancelled()

    def progress(self, frac: float, msg: str = "", force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last < 0.35:
            return
        self._last = now
        with session_scope() as s:
            st = s.query(JobStep).filter_by(job_id=self.job_id, step=self.step).one_or_none()
            if st:
                st.progress, st.message = float(max(0, min(1, frac))), msg
            emit(s, self.project_id, self.job_id, "progress", step=self.step, progress=round(frac, 3), message=msg)
            s.commit()  # live progress for SSE readers; steps are idempotent so partial commits are safe


def get_artifact(db, project_id: str, name: str) -> Artifact | None:
    return db.query(Artifact).filter_by(project_id=project_id, name=name).order_by(Artifact.created_at.desc()).first()


def put_artifact(db, project_id: str, step: str, name: str, path: str, hash_: str, meta: dict | None = None) -> Artifact:
    for old in db.query(Artifact).filter_by(project_id=project_id, name=name).all():
        db.delete(old)
    a = Artifact(project_id=project_id, step=step, name=name, path=path, hash=hash_, meta=meta or {})
    db.add(a)
    return a


Hook = Callable[[Ctx], None]
