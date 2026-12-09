from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Project, Segment
from app.qc import engine


def run_stage(db: Session, p: Project, stage: str, seg_ids: list[str] | None, opts: dict) -> dict:
    q = db.query(Segment).filter_by(project_id=p.id)
    if seg_ids is not None:
        q = q.filter(Segment.id.in_(seg_ids))
    segs = q.order_by(Segment.start_ms).all()
    merged = {**((p.settings or {}).get("qc") or {}), **opts}
    # same-speaker overlap needs the whole project even when re-running a subset
    scope = segs if seg_ids is None else segs
    issues = engine.check_segments(db, p, scope, stage, merged)
    run = engine.persist(db, p.id, stage, issues, seg_ids)
    return {"run_id": run.id, **run.summary}
