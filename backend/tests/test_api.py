import pytest
from fastapi.testclient import TestClient

from app.api.deps import reset_limits
from app.jobs.worker import Worker
from app.main import app
from tests.helpers import make_user, sample_video


@pytest.fixture()
def client():
    reset_limits()
    with TestClient(app) as c:
        yield c


def login(c, email, pw="Password123"):
    r = c.post("/api/dub/v2/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    return r.json()


def drain():
    w = Worker()
    while w.run_once():
        pass


def upload(c, pid, path):
    data = open(path, "rb").read()
    r = c.post(f"/api/dub/v2/projects/{pid}/upload", json={"name": "my video.mp4", "size": len(data)})
    assert r.status_code == 200, r.text
    aid = r.json()["asset_id"]
    off = 0
    step = 40000
    while off < len(data):
        rr = c.put(f"/api/dub/v2/projects/{pid}/upload/{aid}", content=data[off:off + step], headers={"Upload-Offset": str(off)})
        assert rr.status_code == 200, rr.text
        off = rr.json()["received"]
    return c.post(f"/api/dub/v2/projects/{pid}/upload/{aid}/complete")


def new_project(c, tmp_path, mode="ai_plus_linguist"):
    r = c.post("/api/dub/v2/projects", json={"name": "Demo", "mode": mode, "source_lang": "en", "dub_lang": "hi", "subtitle_langs": ["en"]})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = upload(c, pid, sample_video(tmp_path))
    assert r.status_code == 200, r.text
    return pid


def test_requires_auth(client):
    assert client.get("/api/dub/v2/projects").status_code == 401


def test_lockout(client):
    make_user("lock@example.com", "linguist")
    for _ in range(5):
        client.post("/api/dub/v2/auth/login", json={"email": "lock@example.com", "password": "bad"})
    r = client.post("/api/dub/v2/auth/login", json={"email": "lock@example.com", "password": "Password123"})
    assert r.status_code == 429


def test_review_flow_and_rbac(client, tmp_path):
    make_user("coord@example.com", "coordinator")
    ling = make_user("ling@example.com", "linguist")
    make_user("other@example.com", "linguist")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path)
    r = client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    assert r.status_code == 200, r.text
    drain()
    st = client.get(f"/api/dub/v2/projects/{pid}/steps").json()
    assert st["state"] == "in_review", st
    segs = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"]
    assert len(segs) >= 4 and all(s["status"] == "in_review" for s in segs)
    assert all(s["has_audio"] for s in segs)  # draft render so linguists can listen
    assert client.post(f"/api/dub/v2/projects/{pid}/members", json={"user_id": ling, "scope": {"all": True}}).status_code == 200
    c2 = TestClient(app)
    login(c2, "other@example.com")
    assert c2.get(f"/api/dub/v2/projects/{pid}").status_code == 404
    assert c2.get(f"/api/dub/v2/projects/{pid}/segments").status_code == 404
    c3 = TestClient(app)
    login(c3, "ling@example.com")
    sid = segs[0]["id"]
    r = c3.patch(f"/api/dub/v2/projects/{pid}/segments/{sid}", json={"translation": "नया अनुवाद", "revision": segs[0]["revision"]})
    assert r.status_code == 200, r.text
    assert r.json()["audio_stale"] is True
    r = c3.patch(f"/api/dub/v2/projects/{pid}/segments/{sid}", json={"translation": "और", "revision": segs[0]["revision"]})
    assert r.status_code == 409 and r.json()["code"] == "revision_conflict"
    assert c3.get(f"/api/dub/v2/projects/{pid}/exports").status_code == 403
    assert c3.post(f"/api/dub/v2/projects/{pid}/signoff", json={}).status_code == 403
    r = c3.post(f"/api/dub/v2/projects/{pid}/segments/{sid}/undo")
    assert r.status_code == 200 and r.json()["translation"] == segs[0]["translation"]
    assert client.post(f"/api/dub/v2/projects/{pid}/segments/bulk", json={"ids": [s["id"] for s in segs], "action": "approve"}).json()["count"] == len(segs)
    r = client.post(f"/api/dub/v2/projects/{pid}/signoff", json={})
    assert r.status_code == 200, r.text
    drain()
    st = client.get(f"/api/dub/v2/projects/{pid}/steps").json()
    assert st["state"] == "exported", st
    ex = client.get(f"/api/dub/v2/projects/{pid}/exports").json()["items"]
    names = {e["name"] for e in ex}
    assert {"dub_audio.wav", "dubbing_script.xlsx", "subtitles_hi_dub.srt", "dubbed_video.mp4", "qc_report.pdf"} <= names
    srt = next(e for e in ex if e["name"] == "subtitles_hi_dub.srt")
    r = client.get(srt["url"])
    assert r.status_code == 200 and "-->" in r.text
    vid = next(e for e in ex if e["name"] == "dubbed_video.mp4")
    r = client.get(vid["url"], headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    assert client.get(srt["url"][:-3] + "abc").status_code == 403


def test_same_speaker_overlap_rejected_and_overlap_line(client, tmp_path):
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    segs = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"]
    a = segs[0]
    r = client.post(f"/api/dub/v2/projects/{pid}/segments", json={"speaker_id": a["speaker_id"], "start": a["start"] + 0.1, "end": a["end"] - 0.1})
    assert r.status_code == 422 and r.json()["code"] == "same_speaker_overlap"
    spk = client.get(f"/api/dub/v2/projects/{pid}/speakers").json()["items"]
    other = next(s for s in spk if s["id"] != a["speaker_id"])
    r = client.post(f"/api/dub/v2/projects/{pid}/segments", json={"speaker_id": other["id"], "start": a["start"] + 0.2, "end": a["start"] + 1.5, "translation": "ठीक है"})
    assert r.status_code == 200 and r.json()["overlap_group_id"]


def test_upload_rejects_non_media(client, tmp_path):
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = client.post("/api/dub/v2/projects", json={"name": "x"}).json()["id"]
    p = tmp_path / "fake.mp4"
    p.write_bytes(b"this is not a video" * 100)
    r = upload(client, pid, p)
    assert r.status_code == 422 and r.json()["code"] == "invalid_media"


def test_budget_kill_switch(client, tmp_path):
    make_user("admin@example.com", "admin")
    login(client, "admin@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    assert client.patch("/api/dub/v2/admin/runtime", json={"kill_switch": True}).status_code == 200
    from app.connectors.base import BudgetExceeded, guard_budget

    with pytest.raises(BudgetExceeded):
        guard_budget(0.01, pid)
    client.patch("/api/dub/v2/admin/runtime", json={"kill_switch": False})
