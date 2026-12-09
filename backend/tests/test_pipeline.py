from pathlib import Path

from app.db.base import session_scope
from app.jobs.queue import get_queue
from app.jobs.worker import Worker
from app.models import Job, JobStep, Project, QcIssue, Segment
from tests.helpers import make_project


def run_pipeline(pid, payload=None, kind="pipeline"):
    with session_scope() as s:
        j = get_queue().enqueue(s, pid, payload or {}, None, kind)
        jid = j.id
    w = Worker()
    while w.run_once():
        pass
    with session_scope() as s:
        return s.get(Job, jid).status, jid


def test_ai_only_end_to_end(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    status, jid = run_pipeline(pid)
    with session_scope() as s:
        p = s.get(Project, pid)
        job = s.get(Job, jid)
        steps = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=jid)}
        segs = s.query(Segment).filter_by(project_id=pid).all()
        issues = s.query(QcIssue).filter_by(project_id=pid).all()
        err = job.error
        state = p.state
    assert status == "done", (err, steps)
    assert len(segs) >= 4
    assert all(x.translation for x in segs)
    assert state in ("exported", "qc_blocked"), (state, [(i.severity, i.check, i.message) for i in issues])
