"""Regressions from the "New principal" video (2026-12-21, 8 minutes, a cartoon with many speakers): the dub existed only for the
first minute, the pipeline took 21 minutes, and pressing Regenerate on one line took minutes. Fakes only: no paid call.

1. The spending limit stopped the voices half way. The step still ended "done", and Retry started AFTER it, so 65 lines stayed
   silent. Now a spending stop fails the voice step (nothing marked failed) and Retry makes only the missing lines.
2. Deep casting (about 0.4 USD per speaker) is limited to what is left after the dub's own cost is set aside.
3. Regenerate: clicks while a job waits join it (one mix, not one per click); the background clean-up is kept per block.
"""
import numpy as np
import pytest
import soundfile as sf

from app.audio import stem_clean
from app.connectors.base import BudgetExceeded, PermanentError
from app.db.base import session_scope
from app.jobs.queue import get_queue
from app.models import Job, JobStep, Project, Segment, Speaker
from app.pipeline import steps_audio
from app.services import budget_plan as bp
from app.services import tts as tsvc
from app.services import voice_audition as aud
from app.services import voice_match as vmatch
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline


def _voiced(pid):
    with session_scope() as s:
        segs = s.query(Segment).filter_by(project_id=pid, kind="dialogue").all()
        return len(segs), sum(1 for x in segs if x.active_audio_id and not x.audio_stale), [x.status_reason or "" for x in segs]


class _InOrder:
    """A pool that runs each job at once, in order: which line is made first is then the same on every run."""

    def submit(self, fn, *a, **kw):
        from concurrent.futures import Future

        f = Future()
        try:
            f.set_result(fn(*a, **kw))
        except BaseException as exc:  # noqa: BLE001
            f.set_exception(exc)
        return f


def _flaky(monkeypatch, fail):
    """Make tsvc.synth raise `fail(n)` (an exception or None) on its n-th call; returns the real call counter."""
    real, calls = tsvc.synth, {"n": 0}
    monkeypatch.setattr(steps_audio, "_POOL", _InOrder())

    def synth(*a, **kw):
        calls["n"] += 1
        err = fail(calls["n"])
        if err:
            raise err
        return real(*a, **kw)

    monkeypatch.setattr(tsvc, "synth", synth)
    return calls


# ----------------------------------------------------------------------------- 1. the dub is never left half voiced
def test_a_spending_stop_fails_the_voice_step_and_retry_makes_only_the_missing_lines(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)  # a normal run first, so there are lines to voice again
    with session_scope() as s:
        for x in s.query(Segment).filter_by(project_id=pid):
            x.audio_stale = True  # every line needs a new voice
    _flaky(monkeypatch, lambda n: BudgetExceeded("This project has reached its spending limit.") if n > 1 else None)
    status, jid = run_pipeline(pid, {"from_step": "voice", "force": True})
    total, voiced, reasons = _voiced(pid)
    with session_scope() as s:
        steps = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=jid)}
        err = s.get(Job, jid).error
    assert status == "failed" and steps["voice"] == "failed", (status, steps)
    assert "spending limit" in err and "Retry" in err
    assert 0 < voiced < total  # some lines were made before the stop, the rest wait
    assert not any(r.startswith("voice generation failed") for r in reasons)  # the lines are waiting, not marked broken
    monkeypatch.undo()  # money is back
    status, _ = run_pipeline(pid, {"from_step": "voice", "force": True})
    total, voiced, _ = _voiced(pid)
    assert status == "done" and voiced == total, (status, voiced, total)


def test_a_line_that_fails_once_gets_one_more_try(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        for x in s.query(Segment).filter_by(project_id=pid):
            x.audio_stale = True
    _flaky(monkeypatch, lambda n: PermanentError("busy") if n == 2 else None)
    status, _ = run_pipeline(pid, {"from_step": "voice", "force": True})
    total, voiced, _ = _voiced(pid)
    assert status == "done" and voiced == total


def test_when_most_lines_fail_the_job_says_so_instead_of_finishing_silent(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        for x in s.query(Segment).filter_by(project_id=pid):
            x.audio_stale = True
    _flaky(monkeypatch, lambda n: PermanentError("service down"))
    status, jid = run_pipeline(pid, {"from_step": "voice", "force": True})
    with session_scope() as s:
        err = s.get(Job, jid).error
    assert status == "failed" and "could not get a voice" in err and "Retry" in err


# ----------------------------------------------------------------------------- 2. the dub's own money is kept
def test_casting_gets_only_what_the_dub_does_not_need():
    reserve = bp.dub_reserve_usd(chars=4700, lines=89, usd_per_char=0.3 / 1000)
    assert 2.0 < reserve < 2.8  # the real 8-minute video: about 1.4 USD of voice plus retakes and the AI helper's per-line work
    assert bp.deep_speaker_count(10, remaining_usd=5.0, reserve_usd=reserve) == 5
    assert bp.deep_speaker_count(10, remaining_usd=2.0, reserve_usd=reserve) == 0  # no room: all speakers cast the free way
    assert bp.deep_speaker_count(3, remaining_usd=50.0, reserve_usd=reserve) == 3
    assert bp.deep_speaker_count(30, remaining_usd=500.0, reserve_usd=reserve) == bp.MAX_DEEP


def test_only_the_most_talkative_speakers_are_cast_deeply(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    deep = []

    def fake_deep(db, p, spk, pool, content, job_id=None, fresh=False):
        deep.append(spk.label)
        return pool, {}

    monkeypatch.setattr(aud, "deep_cast", fake_deep)
    with session_scope() as s:
        p = s.get(Project, pid)
        base = s.query(Speaker).filter_by(project_id=pid).first()
        spks = [base]
        for i in range(3):
            spks.append(Speaker(project_id=pid, label=f"extra_{i}", name=f"Extra {i}", gender="male", age="adult"))
            s.add(spks[-1])
        s.flush()
        for x in spks:
            x.voice_locked, x.gender, x.age = False, "male", "adult"
        said = {spks[2].id: 900.0, spks[0].id: 500.0, spks[1].id: 40.0, spks[3].id: 10.0}
        vmatch.auto_assign(s, p, spks, dry_run=True, deep=True, deep_limit=2, weight=said)
    assert spks[2].label in deep and set(deep) <= {spks[2].label, spks[0].label}  # only the two who speak most, never the quiet ones


# ----------------------------------------------------------------------------- 3. regenerate must not cost a full mix each click
def test_clicks_while_a_regen_waits_join_it(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    steps = ["voice", "fit_audio", "mix"]
    with session_scope() as s:
        q = get_queue()
        a = q.enqueue(s, pid, {"segment_ids": ["a"], "only_steps": steps, "draft": True}, None, kind="regen")
        b = q.enqueue(s, pid, {"segment_ids": ["b", "a"], "only_steps": steps, "draft": True}, None, kind="regen")
        remix = q.enqueue(s, pid, {"segment_ids": [], "only_steps": ["mix"], "draft": True}, None, kind="regen")
        other = q.enqueue(s, pid, {"segment_ids": ["c"], "only_steps": steps + ["qc_export"], "draft": True}, None, kind="regen")
        assert a.id == b.id and sorted(a.payload["segment_ids"]) == ["a", "b"]
        assert remix.id != a.id and other.id != a.id  # a different kind of job is never mixed in
        assert s.query(Job).filter_by(project_id=pid, kind="regen").count() == 3


def test_a_running_regen_is_not_changed_by_a_new_click(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    steps = ["voice", "fit_audio", "mix"]
    with session_scope() as s:
        q = get_queue()
        a = q.enqueue(s, pid, {"segment_ids": ["a"], "only_steps": steps}, None, kind="regen")
        a.status = "running"
        b = q.enqueue(s, pid, {"segment_ids": ["b"], "only_steps": steps}, None, kind="regen")
        assert b.id != a.id and a.payload["segment_ids"] == ["a"]


def _stems(tmp_path, seconds=200, sr=16000):
    rng = np.random.default_rng(3)
    v = (rng.standard_normal((seconds * sr, 2)) * 0.05).astype("float32")
    b = (rng.standard_normal((seconds * sr, 2)) * 0.03).astype("float32")
    paths = []
    for name, x in (("o", v + b), ("v", v), ("b", b)):
        p = tmp_path / f"{name}.wav"
        sf.write(p, x, sr, subtype="FLOAT")
        paths.append(str(p))
    return paths


def test_background_clean_up_is_kept_per_block_and_gives_the_same_sound(tmp_path, monkeypatch):
    o, v, b = _stems(tmp_path)
    cache = str(tmp_path / "blocks")
    made = {"n": 0}
    real = stem_clean.clean_block

    def counting(*a, **kw):
        made["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(stem_clean, "clean_block", counting)
    lines = [(5_000, 8_000)]
    stem_clean.clean_background(o, v, b, str(tmp_path / "1.wav"), regions=lines, cache_dir=cache)
    cold = made["n"]
    assert cold >= 3
    stem_clean.clean_background(o, v, b, str(tmp_path / "2.wav"), regions=lines, cache_dir=cache)
    assert made["n"] == cold  # nothing changed: nothing cleaned again
    lines2 = lines + [(190_000, 193_000)]  # one more dub line, at the far end
    stem_clean.clean_background(o, v, b, str(tmp_path / "3.wav"), regions=lines2, cache_dir=cache)
    assert 1 <= made["n"] - cold <= 2  # only the block(s) near the new line
    stem_clean.clean_background(o, v, b, str(tmp_path / "4.wav"), regions=lines2)  # no cache at all
    a, c = sf.read(tmp_path / "3.wav")[0], sf.read(tmp_path / "4.wav")[0]
    assert float(np.abs(a - c).max()) == pytest.approx(0.0, abs=1e-6)


def test_a_broken_cache_file_is_made_again(tmp_path):
    o, v, b = _stems(tmp_path, seconds=40)
    cache = tmp_path / "blocks"
    stem_clean.clean_background(o, v, b, str(tmp_path / "1.wav"), cache_dir=str(cache))
    for f in cache.glob("blk_*.npz"):
        f.write_bytes(b"not a cache")
    stem_clean.clean_background(o, v, b, str(tmp_path / "2.wav"), cache_dir=str(cache))
    assert float(np.abs(sf.read(tmp_path / "1.wav")[0] - sf.read(tmp_path / "2.wav")[0]).max()) < 1e-6


def test_delivery_is_judged_in_parallel_with_the_same_result(tmp_path):
    """Step 7b ran one call after another (89 calls, 4 minutes on the real video). Same lines, same answers, shared waiting."""
    pid = make_project(tmp_path, "ai_only")
    status, _ = run_pipeline(pid)
    with session_scope() as s:
        segs = s.query(Segment).filter_by(project_id=pid, kind="dialogue").all()
    assert status == "done" and segs and all(x.delivery for x in segs)


def test_the_speaker_split_setting_is_part_of_the_transcript_cache_key():
    from app.pipeline.steps_media import _split_setting

    class T:
        cfg = {"diarization_threshold": 0.12}

    assert _split_setting(T()) == 0.12 and _split_setting(object()) is None


# ----------------------------------------------------------------------------- 4. a 2-minute video must not wait ten minutes for casting
def test_a_speaker_with_almost_no_speech_is_never_cast_deeply(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    deep = []

    def fake_deep(db, p, spk, pool, content, job_id=None, fresh=False):
        deep.append(spk.label)
        return pool, {}

    monkeypatch.setattr(aud, "deep_cast", fake_deep)
    with session_scope() as s:
        p = s.get(Project, pid)
        a = s.query(Speaker).filter_by(project_id=pid).first()
        b = Speaker(project_id=pid, label="three_words", name="Three", gender="male", age="adult")
        s.add(b)
        s.flush()
        for x in (a, b):
            x.voice_locked, x.gender, x.age = False, "male", "adult"
        vmatch.auto_assign(s, p, [a, b], dry_run=True, deep=True, no_deep={b.id})
    assert "three_words" not in deep


def test_the_voices_are_listened_to_ahead_in_one_go_and_only_once(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    calls = []
    monkeypatch.setattr(aud, "voice_traits", lambda db, p, voices, job_id=None: calls.append([v.id for v in voices]) or 0)
    monkeypatch.setattr(aud, "deep_cast", lambda db, p, spk, pool, content, job_id=None, fresh=False: (pool, {}))
    with session_scope() as s:
        p = s.get(Project, pid)
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.voice_locked = False
        vmatch.auto_assign(s, p, [sp], dry_run=True, deep=True)
    assert len(calls) == 1 and len(calls[0]) == len(set(calls[0]))


def test_a_busy_database_does_not_end_the_heartbeat(monkeypatch):
    """The speaker step held the database's write lock for minutes; the first late heartbeat raised and the thread ended for good, so
    the job's lease ran out while it was still working (seen on the real project: lease 7 minutes old, job alive)."""
    import threading

    from app.jobs import worker as w

    beats = {"n": 0}

    class Q:
        def claim(self, wid):
            return "j" if not beats.get("claimed") and beats.update(claimed=1) is None else None

        def heartbeat(self, jid, wid):
            beats["n"] += 1
            if beats["n"] == 1:
                raise RuntimeError("database is locked")

        def finish(self, *a):
            pass

    monkeypatch.setattr(w, "get_queue", lambda: Q())
    monkeypatch.setattr(w.get_settings(), "lease_s", 0.03)

    def slow_job(jid):
        threading.Event().wait(0.4)
        return "done"

    monkeypatch.setattr(w.runner, "run_job", slow_job)
    w.Worker().run_once()
    assert beats["n"] >= 3
