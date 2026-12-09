"""Fault injection: slow, failing, garbage and wrong-length connector output; worker killed mid-step."""
from datetime import timedelta

import pytest

from app.connectors import registry
from app.db.base import session_scope
from app.jobs.queue import get_queue
from app.jobs.worker import Worker
from app.models import Job, JobStep, Project, QcIssue, Segment
from app.models.core import now
from app.pipeline import steps_text
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline


def _state(pid):
    with session_scope() as s:
        return s.get(Project, pid).state, [(g.status, g.status_reason) for g in s.query(Segment).filter_by(project_id=pid)]


def test_wrong_length_tts_flags_lines_but_job_finishes(tmp_path):
    registry.set_extra("tts", mode="wrong_length", stretch=6.0)
    pid = make_project(tmp_path, "ai_only")
    status, _ = run_pipeline(pid)
    assert status == "done"
    state, segs = _state(pid)
    assert any(st == "needs_review" for st, _ in segs), segs  # flagged, not silently dropped
    with session_scope() as s:
        checks = {i.check for i in s.query(QcIssue).filter_by(project_id=pid)}
    assert "needs_review" in checks or "overrun" in checks


def test_garbage_tts_caught_by_roundtrip_qc(tmp_path):
    registry.set_extra("tts", mode="garbage")
    pid = make_project(tmp_path, "ai_only", settings={"qc": {"roundtrip": True}})
    run_pipeline(pid)
    with session_scope() as s:
        issues = [(i.check, i.severity) for i in s.query(QcIssue).filter_by(project_id=pid)]
    assert ("roundtrip", "major") in issues, issues


def test_garbage_translation_flagged(tmp_path):
    registry.set_extra("translation", mode="garbage")
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    state, segs = _state(pid)
    assert all(st == "needs_review" for st, _ in segs)
    assert state == "qc_blocked" or state == "exported"


def test_failing_connector_retries_then_dead_letters(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    registry.set_extra("transcription", mode="fail")
    pid = make_project(tmp_path, "ai_only")
    with session_scope() as s:
        j = get_queue().enqueue(s, pid, {}, None)
        jid = j.id
        s.flush()
    w = Worker()
    for _ in range(3):
        w.run_once()
        with session_scope() as s:
            jj = s.get(Job, jid)
            jj.run_after = now() - timedelta(seconds=1)
    with session_scope() as s:
        jj = s.get(Job, jid)
        assert jj.status == "dead" and jj.attempts == 3
        assert jj.error  # clear message recorded


def test_slow_connector_still_completes(tmp_path):
    registry.set_extra("llm", mode="slow", delay_s=0.01)
    pid = make_project(tmp_path, "ai_only")
    assert run_pipeline(pid)[0] == "done"


def test_worker_killed_mid_step_resumes(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    with session_scope() as s:
        jid = get_queue().enqueue(s, pid, {}, None).id
    real = steps_text.run_translate

    def crash(db, c):
        raise SystemExit("simulated kill -9")

    monkeypatch.setattr(steps_text, "run_translate", crash)
    # the STEPS table captured the function object at import time, so patch there too
    from app.pipeline import runner

    idx = runner.ORDER.index("translate")
    old = runner.STEPS[idx]
    runner.STEPS[idx] = (old[0], old[1], crash, old[3])
    try:
        w = Worker()
        with pytest.raises(SystemExit):
            w.run_once()
    finally:
        runner.STEPS[idx] = old
    with session_scope() as s:
        j = s.get(Job, jid)
        assert j.status == "running"  # nobody finished it
        j.lease_expires = now() - timedelta(seconds=5)  # lease expired: the worker is dead
    assert Worker().run_once()
    with session_scope() as s:
        j = s.get(Job, jid)
        steps = {x.step: (x.status, x.message) for x in s.query(JobStep).filter_by(job_id=jid)}
        assert j.status == "done", j.error
        assert steps["extract"][0] == "skipped"  # finished work was not repeated
        assert steps["translate"][0] == "done"
    assert real


def test_cancel_stops_job(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    with session_scope() as s:
        jid = get_queue().enqueue(s, pid, {}, None).id
        get_queue().cancel(s, jid)
    with session_scope() as s:
        assert s.get(Job, jid).status == "cancelled"


def test_rerun_from_step_skips_unchanged_and_changing_tts_only_redoes_voice(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    status, jid = run_pipeline(pid, {"from_step": "voice", "force": True})
    with session_scope() as s:
        steps = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=jid)}
    assert steps["separate"] == "skipped" and steps["translate"] == "skipped"
    assert steps["voice"] == "done" and steps["mix"] in ("done", "skipped") and steps["qc_export"] == "done"
