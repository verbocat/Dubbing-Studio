"""A job left running by a closed backend is recovered or cleared on its own; the studio can see what is running."""
import os
import socket
from datetime import timedelta

from app.db.base import session_scope
from app.jobs import queue as q
from app.jobs.queue import get_queue
from app.models import Job, JobStep, Project
from app.models.core import now
from tests.helpers import make_project


def _job(pid, **kw):
    with session_scope() as s:
        j = Job(project_id=pid, payload={"from_step": "mix", "force": True}, status="running", **kw)
        s.add(j)
        s.flush()
        return j.id


def _dead_pid() -> int:
    import subprocess
    import sys

    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_owner_of_a_closed_backend_is_dead_but_this_process_and_other_computers_are_not():
    me = socket.gethostname()
    assert q._owner_is_dead(f"{me}-{_dead_pid()}-ab12")
    assert not q._owner_is_dead(f"{me}-{os.getpid()}-ab12")
    assert not q._owner_is_dead(f"another-computer-{_dead_pid()}-ab12")
    assert not q._owner_is_dead(None)


def test_job_of_a_dead_worker_is_handed_back_at_once_and_stops_blocking(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    jid = _job(pid, lease_owner=f"{socket.gethostname()}-{_dead_pid()}-ab12", lease_expires=now() + timedelta(seconds=50))
    with session_scope() as s:
        assert get_queue().recover_orphans(s, pid) == 1
        assert s.get(Job, jid).lease_expires < now()  # a live worker can claim it right now
    assert get_queue().claim("w-test") == jid  # and does


def test_long_lapsed_job_with_nobody_taking_it_over_is_marked_stopped_so_a_new_one_can_start(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    jid = _job(pid, lease_owner="other-host-1-ab12", lease_expires=now() - timedelta(seconds=q.STALE_AFTER_S + 30))
    with session_scope() as s:
        j = get_queue().enqueue(s, pid, {"from_step": "mix", "force": True}, None)  # no "already processing" error
        assert s.get(Job, jid).status == "dead" and "Nothing was lost" in s.get(Job, jid).error
        assert j.status == "queued"


def test_cancel_ends_a_job_nobody_is_running_but_only_asks_a_live_one(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    stale = _job(pid, lease_owner="other-host-1-ab12", lease_expires=now() - timedelta(seconds=5))
    live = _job(pid, lease_owner="other-host-2-ab12", lease_expires=now() + timedelta(seconds=40))
    with session_scope() as s:
        get_queue().cancel(s, stale)
        get_queue().cancel(s, live)
        assert s.get(Job, stale).status == "cancelled"
        assert s.get(Job, live).status == "running" and s.get(Job, live).cancel_requested  # the worker stops at its next check


def test_active_job_endpoint_gives_plain_progress(tmp_path):
    from app.api.projects import _plain_job

    pid = make_project(tmp_path, "ai_only")
    jid = _job(pid, lease_owner="other-host-2-ab12", lease_expires=now() + timedelta(seconds=40))
    with session_scope() as s:
        s.add(JobStep(job_id=jid, project_id=pid, step="voice", status="skipped"))
        s.add(JobStep(job_id=jid, project_id=pid, step="mix", status="running", progress=0.5))
        s.add(JobStep(job_id=jid, project_id=pid, step="qc_export", status="pending"))
        s.flush()
        out = _plain_job(s, s.get(Job, jid))
        assert out["title"] == "Re-mixing the final audio" and out["step"] and out["progress"] == 0.25
        assert not out["stalled"] and out["steps_total"] == 2
        assert s.get(Project, pid)
