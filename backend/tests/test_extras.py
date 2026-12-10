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
