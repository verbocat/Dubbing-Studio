"""Admin: cost-per-day series and audit log names (fake services only, no paid calls)."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.deps import reset_limits
from app.db.base import session_scope
from app.main import app
from app.models import ConnectorCall, Speaker, Voice
from app.models.core import now
from tests.helpers import make_project, make_user

API = "/api/dub/v2"


@pytest.fixture()
def client():
    reset_limits()
    with TestClient(app) as c:
        yield c


def login(c, email, pw="Password123"):
    r = c.post(f"{API}/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf"]


def _call(cost, hours_ago, status="ok", conn="elevenlabs.tts", pid=None):
    with session_scope() as s:
        s.add(ConnectorCall(connector=conn, operation="x", cost_usd=cost, status=status, project_id=pid, created_at=now() - timedelta(hours=hours_ago)))


def test_usage_gives_every_day_and_matching_totals(client, tmp_path):
    make_user("admin@example.com", "admin", name="Asha Admin")
    login(client, "admin@example.com")
    pid = make_project(tmp_path)
    _call(1.0, 0.1, pid=pid)
    _call(2.24, 0.2, conn="gemini")
    _call(0.5, 49)  # two days ago
    _call(9.0, 1, status="error")  # failed calls are not money spent, same as the budget guard
    _call(4.0, 24 * 20)  # outside a 14 day window
    r = client.get(f"{API}/admin/usage", params={"days": 14, "tz_offset_min": 0}).json()
    assert len(r["by_day"]) == 14  # zero days are included so the chart has a bar slot for each day
    assert r["by_day"][-1]["cost_usd"] == pytest.approx(3.24)
    assert sum(d["cost_usd"] for d in r["by_day"]) == pytest.approx(r["total_usd"]) == pytest.approx(3.74)
    assert sum(c["cost_usd"] for c in r["by_connector"]) == pytest.approx(r["total_usd"])
    assert r["today_usd"] == pytest.approx(3.24)
    assert r["by_status"]["error"] == 1
    assert r["by_project"][0]["name"] == "Test"


def test_usage_uses_viewer_time_zone(client):
    make_user("admin@example.com", "admin")
    login(client, "admin@example.com")
    _call(1.0, 0.01)
    ist = client.get(f"{API}/admin/usage", params={"days": 7, "tz_offset_min": 330}).json()
    assert len(ist["by_day"]) == 7 and ist["today_usd"] == pytest.approx(1.0)


def test_audit_shows_who_and_readable_names(client, tmp_path):
    uid = make_user("admin@example.com", "admin", name="Asha Admin")
    login(client, "admin@example.com")
    pid = make_project(tmp_path, owner=uid)
    with session_scope() as s:
        v = Voice(name="Warm Narrator", provider="fake", provider_voice_id="fv1", source="library", in_account=True)
        sp = Speaker(project_id=pid, label="SPEAKER_00", name="Ravi")
        s.add_all([v, sp])
        s.flush()
        vid, sid = v.id, sp.id
    from app.services.common import audit

    with session_scope() as s:
        audit(s, uid, "speaker.voice", pid, sid, voice=vid)
    r = client.get(f"{API}/admin/audit").json()
    rows = {x["action"]: x for x in r["items"]}
    assert rows["auth.login"]["who"] == "Asha Admin"
    sv = rows["speaker.voice"]
    assert sv["who"] == "Asha Admin" and sv["who_email"] == "admin@example.com"
    assert sv["project_name"] == "Test"
    assert sv["target_name"] == "Speaker: Ravi" and sv["data"]["voice_name"] == "Warm Narrator"
    assert sv["target"] == sid  # raw id still there, shown small


def test_audit_keeps_name_of_deleted_project(client, tmp_path):
    uid = make_user("admin@example.com", "admin", name="Asha Admin")
    login(client, "admin@example.com")
    pid = make_project(tmp_path, owner=uid)
    assert client.delete(f"{API}/projects/{pid}").status_code == 200
    r = client.get(f"{API}/admin/audit", params={"action": "project.delete"}).json()
    row = r["items"][0]
    assert row["who"] == "Asha Admin" and row["project_name"] == "Test (deleted)" and row["target_name"] == "Project: Test"
