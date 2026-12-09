import io

from fastapi.testclient import TestClient

from app.api.deps import reset_limits
from app.main import app
from app.storage.local import get_storage
from tests.helpers import make_user
from tests.test_api import drain, login, new_project


def client():
    reset_limits()
    return TestClient(app)


def test_voice_library_preview_add_delete_with_replacement(tmp_path):
    make_user("coord@example.com", "coordinator")
    with client() as c:
        login(c, "coord@example.com")
        r = c.post("/api/dub/v2/voices/explore", json={"language": "hi", "q": ""})
        assert r.status_code == 200 and r.json()["items"]
        v1, v2 = r.json()["items"][:2]
        r = c.post(f"/api/dub/v2/voices/{v1['id']}/preview", json={"text": "नमस्ते दुनिया", "language": "hi"})
        assert r.status_code == 200, r.text
        assert c.get(r.json()["url"]).status_code == 200
        assert c.post(f"/api/dub/v2/voices/{v1['id']}/add").json()["in_account"] is True
        mine = c.get("/api/dub/v2/voices?scope=mine").json()
        assert mine["total"] >= 2
        pid = new_project(c, tmp_path, "ai_only")
        c.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
        drain()
        spk = c.get(f"/api/dub/v2/projects/{pid}/speakers").json()["items"][0]
        used = spk["voice_id"]
        r = c.delete(f"/api/dub/v2/voices/{used}")
        assert r.status_code == 409 and r.json()["code"] == "replacement_required"
        other = next(v for v in c.get("/api/dub/v2/voices?scope=mine").json()["items"] if v["id"] != used)
        assert c.delete(f"/api/dub/v2/voices/{used}?replacement={other['id']}").status_code == 200
        spk2 = next(s for s in c.get(f"/api/dub/v2/projects/{pid}/speakers").json()["items"] if s["id"] == spk["id"])
        assert spk2["voice_id"] == other["id"]
        segs = c.get(f"/api/dub/v2/projects/{pid}/segments?speaker_id={spk['id']}").json()["items"]
        assert all(s["audio_stale"] for s in segs)  # voice change invalidates audio


def test_clone_requires_consent_then_encrypts_and_deletes_with_project(tmp_path):
    make_user("coord@example.com", "coordinator")
    with client() as c:
        login(c, "coord@example.com")
        pid = new_project(c, tmp_path, "ai_only")
        c.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
        drain()
        spk = c.get(f"/api/dub/v2/projects/{pid}/speakers").json()["items"][0]
        sample = c.get(f"/api/dub/v2/projects/{pid}/speakers/{spk['id']}/clone-sample").json()
        assert "rights" in sample["warning"] and sample["lines"] is not None
        # no consent -> refused
        r = c.post(f"/api/dub/v2/projects/{pid}/speakers/{spk['id']}/clone", json={})
        assert r.status_code == 403 and r.json()["code"] == "consent_required"
        # a consent without a document is refused
        r = c.post("/api/dub/v2/consents", data={"consenter": "Asha Rao", "scope": "Dub into Hindi"}, files={"document": ("c.pdf", io.BytesIO(b""), "application/pdf")})
        assert r.status_code == 422
        r = c.post("/api/dub/v2/consents", data={"consenter": "Asha Rao", "scope": "Dub into Hindi", "project_id": pid},
                   files={"document": ("c.pdf", io.BytesIO(b"%PDF signed"), "application/pdf")})
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        segs = c.get(f"/api/dub/v2/projects/{pid}/segments?speaker_id={spk['id']}").json()["items"]
        r = c.post(f"/api/dub/v2/projects/{pid}/speakers/{spk['id']}/clone", json={"consent_id": cid, "segment_ids": [s["id"] for s in segs[:2]]})
        assert r.status_code == 200, r.text
        j = r.json()
        assert not j["fallback"] and j["voice"]["source"] == "clone" and j["voice"]["consent"]
        vid = j["voice"]["id"]
        key = f"voices/{vid}/sample.enc"
        st = get_storage()
        assert st.exists(key) and not st.path(key).read_bytes().startswith(b"RIFF")  # encrypted at rest
        # clones are private, and linguists cannot clone
        make_user("ling@example.com", "linguist")
        c2 = client()
        login(c2, "ling@example.com")
        assert c2.post("/api/dub/v2/consents", data={"consenter": "x y", "scope": "abc"}, files={"document": ("c.pdf", io.BytesIO(b"x"), "application/pdf")}).status_code == 403
        # deleting the project removes the clone, its sample and logs it
        assert c.delete(f"/api/dub/v2/projects/{pid}").status_code == 200
        assert not st.exists(key)
        from app.db.base import session_scope
        from app.models import AuditLog, Voice

        with session_scope() as s:
            assert s.get(Voice, vid) is None
            actions = {a.action for a in s.query(AuditLog)}
        assert {"clone.create", "clone.delete", "consent.create"} <= actions


def test_security_headers_and_path_traversal(tmp_path):
    make_user("coord@example.com", "coordinator")
    with client() as c:
        r = c.get("/health")
        assert r.headers["x-content-type-options"] == "nosniff"
        login(c, "coord@example.com")
        assert c.get("/api/dub/v2/files/../../etc/passwd?exp=9999999999&uid=x&sig=y").status_code in (403, 404)
        r = c.get("/api/dub/v2/files/p/abc/..%2f..%2fsecret?exp=9999999999&uid=x&sig=y")
        assert r.status_code in (400, 403, 404)
        big = c.post("/api/dub/v2/projects", content=b"x" * (3 * 1024 * 1024), headers={"content-type": "application/json"})
        assert big.status_code == 413
