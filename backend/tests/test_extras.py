import subprocess
import sys
from pathlib import Path

from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]


def test_alembic_migration_matches_models(tmp_path):
    import os

    env = {**os.environ, "DATA_DIR": str(tmp_path), "DATABASE_URL": ""}
    for cmd in (["upgrade", "head"], ["check"]):
        r = subprocess.run([sys.executable, "-m", "alembic", *cmd], cwd=BACKEND, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    assert (tmp_path / "dubbing.db").exists()  # DATABASE_URL derived from DATA_DIR


def test_words_fades_profiles_estimate_and_track_delete(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    seg = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]
    w = client.get(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}/words").json()["items"]
    assert w and w[0]["end"] > w[0]["start"]
    r = client.patch(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}", json={"fade_in_ms": 120, "fade_out_ms": 9999, "revision": seg["revision"]})
    assert r.status_code == 200 and r.json()["fade_in_ms"] == 120 and r.json()["fade_out_ms"] == 5000
    ids = {p["id"] for p in client.get("/api/dub/v2/loudness-profiles").json()["items"]}
    assert {"netflix", "ebu_r128", "web", "custom"} <= ids
    est = client.post("/api/dub/v2/projects/estimate", json={"duration_s": 600, "mode": "ai_only"}).json()
    assert est["total_usd"] == 0 and len(est["lines"]) == 5
    tr = client.get(f"/api/dub/v2/projects/{pid}/tracks").json()["items"]
    assert client.delete(f"/api/dub/v2/projects/{pid}/tracks/{tr[0]['id']}").status_code in (200, 409)


def test_regenerate_rebuilds_the_mix(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import JobStep

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    seg = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]
    jid = client.post(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}/regenerate").json()["job_id"]
    drain()
    with session_scope() as s:
        steps = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=jid)}
    assert steps["voice"] == "done" and steps["fit_audio"] == "done" and steps["mix"] == "done"


def _add_sound(pid, translation, speaker):
    from app.db.base import session_scope
    from app.models import Segment, Speaker

    with session_scope() as s:
        spk = s.query(Speaker).filter_by(project_id=pid).first() if speaker else None
        seg = Segment(project_id=pid, idx=99, start_ms=1000, end_ms=1800, text="[laughs]", translation=translation,
                      speaker_id=spk.id if spk else None, kind="effort_non_speech", status="approved", audio_stale=False,
                      status_reason="non-speech: leave" if not translation else "non-speech: dub")
        s.add(seg)
        s.flush()
        return seg.id


def _audio_of(sid):
    from app.db.base import session_scope
    from app.models import Segment, SegmentAudio

    with session_scope() as s:
        seg = s.get(Segment, sid)
        a = s.get(SegmentAudio, seg.active_audio_id) if seg.active_audio_id else None
        return (a.source, a.provider, a.duration_ms) if a else None


def test_sound_line_leave_keeps_the_original_sound(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "", speaker=False)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    got = _audio_of(sid)
    assert got and got[0] == "original" and got[2] > 500


def test_sound_line_dub_is_spoken_by_the_speakers_voice(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "[laughs]", speaker=True)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    got = _audio_of(sid)
    assert got and got[0] == "tts" and got[1] == "fake"


def test_elevenlabs_sound_line_keeps_its_tag():
    from app.connectors.base import PermanentError, TTSRequest
    from app.connectors.real.elevenlabs import ElevenLabsTTS

    t = ElevenLabsTTS()
    assert t.adapt_text(TTSRequest(text="[laughs]", language="hi", voice_id="v", model="eleven_v3", delivery=None, rate=1.0)) == "[laughs] ha ha ha"
    try:
        t.adapt_text(TTSRequest(text="[laughs]", language="hi", voice_id="v", model="eleven_multilingual_v2", delivery=None, rate=1.0))
        raise AssertionError("expected a clear error")
    except PermanentError as e:
        assert "cannot perform" in str(e)


def test_a_voice_failure_is_cleared_once_the_voice_works(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "[laughs]", speaker=True)
    with session_scope() as s:
        seg = s.get(Segment, sid)
        seg.status, seg.status_reason = "needs_review", "voice generation failed: ElevenLabs rejected the request (400)"
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    with session_scope() as s:
        seg = s.get(Segment, sid)
        assert seg.status == "audio_rendered" and not seg.status_reason
