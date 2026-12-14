from app.db.base import session_scope
from app.models import QcIssue, Segment, Speaker, Voice
from app.services import voices as vsvc
from tests.helpers import make_project, make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401
from tests.test_pipeline import run_pipeline


def test_voice_from_another_service_is_not_used_and_blocks_export(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        foreign = Voice(provider="elevenlabs", provider_voice_id="x", name="Elsewhere", source="library", in_account=True, languages=["hi", "en"])
        s.add(foreign)
        s.flush()
        assert not vsvc.usable(foreign)  # active voices service is the fake
        assert vsvc.suggest(s, "", "hi", set()).provider == "fake"  # never suggests the foreign one
        for sp in s.query(Speaker).filter_by(project_id=pid):
            sp.voice_id = foreign.id
        for g in s.query(Segment).filter_by(project_id=pid):
            g.audio_stale, g.active_audio_id = True, None
    run_pipeline(pid, {"from_step": "voice", "force": True})
    with session_scope() as s:
        reasons = [g.status_reason for g in s.query(Segment).filter_by(project_id=pid, kind="dialogue")]
        assert reasons and all("belongs to another service" in r for r in reasons)
        assert s.query(QcIssue).filter_by(project_id=pid, check="no_audio", severity="blocker").count() >= 1


def _lib_voice(s, **kw):
    v = Voice(provider="fake", provider_voice_id=kw.pop("pvid"), name=kw.pop("name"), source="library", in_account=kw.pop("in_account", False),
              languages=kw.pop("languages", ["hi"]), gender="male", age="adult", accent="", licence="library voice: check licence", **kw)
    s.add(v)
    s.flush()
    return v


def test_a_native_hindi_library_voice_beats_an_english_voice_and_is_added_only_when_chosen(tmp_path, monkeypatch):
    from app.services import voice_match as vmatch

    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    added = []

    def add(db, v, user_id=None):
        added.append(v.name)
        v.in_account = True
        return v

    monkeypatch.setattr(vsvc, "ensure_in_account", add)
    with session_scope() as s:
        from app.models import Project

        p = s.get(Project, pid)
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.voice_locked, sp.gender, sp.age, sp.notes = False, "male", "adult", ""
        english = _lib_voice(s, pvid="en1", name="Multi", in_account=True, languages=["en", "hi", "fr", "de"])
        native = _lib_voice(s, pvid="own/hi1", name="Native Hindi", languages=["hi"])
        pts_e, why_e = vmatch.score(english, gender="male", age="adult", tone="", lang="hi", taken=set())
        pts_n, why_n = vmatch.score(native, gender="male", age="adult", tone="", lang="hi", taken=set())
        assert pts_n > pts_e and "native hi voice" in why_n and "native hi voice" not in why_e
        dry = vmatch.auto_assign(s, p, [sp], include_library=True, dry_run=True)
        assert dry[0]["voice"]["name"] == "Native Hindi" and added == []  # a dry run never touches the account
        res = vmatch.auto_assign(s, p, [sp], include_library=True)
        assert res[0]["voice"]["name"] == "Native Hindi" and added == ["Native Hindi"] and "added to your voice account" in res[0]["reasons"]


def test_when_the_account_refuses_a_library_voice_the_next_best_voice_is_used(tmp_path, monkeypatch):
    from app.connectors.base import PermanentError
    from app.models import Project
    from app.services import voice_match as vmatch

    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)

    def refuse(db, v, user_id=None):
        raise PermanentError("voice slot limit reached on this plan")

    monkeypatch.setattr(vsvc, "ensure_in_account", refuse)
    with session_scope() as s:
        p = s.get(Project, pid)
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.voice_locked, sp.gender, sp.age = False, "male", "adult"
        _lib_voice(s, pvid="own/hi2", name="Too Many Slots", languages=["hi"])
        refused = s.query(Voice).filter_by(name="Too Many Slots").one()
        _lib_voice(s, pvid="en2", name="Account Voice", in_account=True, languages=["hi", "en"])
        res = vmatch.auto_assign(s, p, [sp], include_library=True)
        got = s.get(Voice, res[0]["voice"]["id"])
        assert got.id != refused.id and got.in_account and not refused.in_account  # the dub carries on with a voice that works


def test_previewing_a_library_voice_never_adds_it_and_choosing_one_for_a_line_does(client, tmp_path, monkeypatch):  # noqa: F811
    added = []
    monkeypatch.setattr(vsvc, "ensure_in_account", lambda db, v, user_id=None: (added.append(v.name), setattr(v, "in_account", True), v)[2])
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    added.clear()  # the pipeline's own casting is not what is tested here
    with session_scope() as s:
        v = _lib_voice(s, pvid="own/hi3", name="Sample Only", languages=["hi"], preview_url="https://example.test/sample.mp3")
        vid = v.id
    r = client.post(f"/api/dub/v2/voices/{vid}/preview", json={"language": "hi"})
    assert r.status_code == 200 and r.json()["url"] == "https://example.test/sample.mp3" and added == []
    seg = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]
    r = client.patch(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}", json={"voice_override_id": vid, "revision": seg["revision"]})
    assert r.status_code == 200 and added == ["Sample Only"]
