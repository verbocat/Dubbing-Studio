"""Small shared helpers: audit log, notifications, job events, project file keys."""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import AuditLog, JobEvent, Notification


def audit(db: Session, user_id: str | None, action: str, project_id: str | None = None, target: str = "", **data) -> None:
    db.add(AuditLog(user_id=user_id, action=action, project_id=project_id, target=target, data=data))


def notify(db: Session, user_id: str, text: str, project_id: str | None = None) -> None:
    db.add(Notification(user_id=user_id, text=text, project_id=project_id))


def emit(db: Session, project_id: str, job_id: str, type_: str, **data) -> None:
    db.add(JobEvent(project_id=project_id, job_id=job_id, type=type_, data=data))


def pkey(project_id: str, *parts: str) -> str:
    return "/".join(["p", project_id, *parts])
