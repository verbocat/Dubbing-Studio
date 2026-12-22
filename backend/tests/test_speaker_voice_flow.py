"""Speakers tab voice flow: "Pick best voices automatically" only suggests a voice per speaker; "Use this voice" applies the suggestion
to ALL the speaker's lines and makes them again in one job; "Change voice" applies a chosen voice and can make the lines again too.
Fake connectors only: no paid call."""
from app.db.base import session_scope
from app.models import Job, Segment, Speaker, Voice
from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401
from tests.test_extras import _speaker_set


def _ready(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    ids = _speaker_set(pid, [("male", "adult", "calm warm"), ("female", "young", "cheerful energetic")])
    with session_scope() as s:  # both start with a voice that is NOT the best one
        wrong = s.query(Voice).filter_by(name="Rohan").first()
        other = s.query(Voice).filter_by(name="Meera").first()
        s.get(Speaker, ids[0]).voice_id = wrong.id
        s.get(Speaker, ids[1]).voice_id = other.id
        s.query(Segment).filter_by(project_id=pid).update({"audio_stale": False})
    return pid, ids


def _regen_jobs(pid):
    with session_scope() as s:
        return [j.payload for j in s.query(Job).filter_by(project_id=pid, kind="regen").all()]


def test_pick_only_suggests_and_use_this_voice_applies_and_regenerates(client, tmp_path):  # noqa: F811
    pid, ids = _ready(client, tmp_path)
    base = f"/api/dub/v2/projects/{pid}"
    r = client.post(f"{base}/speakers/auto-voices", json={"propose": True, "redetect": True})
    assert r.status_code == 200, r.text
    assert r.json()["proposed"] is True
    with session_scope() as s:  # nothing changed yet: same voice, no line made stale, no job
        assert s.get(Voice, s.get(Speaker, ids[0]).voice_id).name == "Rohan"
        assert not s.query(Segment).filter_by(project_id=pid, audio_stale=True).count()
    assert not _regen_jobs(pid)
    sp = next(x for x in client.get(f"{base}/speakers").json()["items"] if x["id"] == ids[0])
    prop = sp["voice_proposal"]
    assert prop and prop["voice"]["name"] != "Rohan" and not prop["same_as_current"] and prop["reasons"]

    est = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"dry_run": True}).json()
    with session_scope() as s:
        mine = [x.id for x in s.query(Segment).filter(Segment.speaker_id == ids[0], Segment.translation != "", Segment.kind != "effort_non_speech")]
        assert s.get(Voice, s.get(Speaker, ids[0]).voice_id).name == "Rohan"  # a dry run changes nothing
    assert est["lines"] == len(mine) > 0 and est["voice"]["name"] == prop["voice"]["name"] and est["est_usd"] >= 0

    with session_scope() as s:  # a line with its own voice follows the speaker's new voice
        seg = s.get(Segment, mine[0])
        seg.voice_override_id = s.query(Voice).filter_by(name="Sara").first().id
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"regenerate": True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["count"] == len(mine) and out["job_id"] and out["changed"]
    assert out["speaker"]["voice"]["name"] == prop["voice"]["name"] and out["speaker"]["voice_proposal"] is None
    assert out["speaker"]["voice_match"]["auto"] and out["speaker"]["voice_match"]["reasons"] == prop["reasons"]
    jobs = _regen_jobs(pid)
    assert len(jobs) == 1 and sorted(jobs[0]["segment_ids"]) == sorted(mine) and "voice" in jobs[0]["only_steps"]
    with session_scope() as s:
        assert s.get(Segment, mine[0]).voice_override_id is None
        others = s.query(Segment).filter(Segment.project_id == pid, Segment.speaker_id != ids[0], Segment.audio_stale.is_(True)).count()
    assert others == 0  # the other speaker's lines are untouched
    drain()  # the job really voices the lines with the new voice
    with session_scope() as s:
        assert not s.query(Segment).filter(Segment.id.in_(mine), Segment.audio_stale.is_(True)).count()


def test_use_this_voice_needs_a_suggestion_and_respects_a_locked_voice(client, tmp_path):  # noqa: F811
    pid, ids = _ready(client, tmp_path)
    base = f"/api/dub/v2/projects/{pid}"
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"regenerate": True})
    assert r.status_code == 422
    client.post(f"{base}/speakers/auto-voices", json={"propose": True})
    with session_scope() as s:
        s.get(Speaker, ids[0]).voice_locked = True
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"regenerate": True})
    assert r.status_code == 409 and not _regen_jobs(pid)


def test_change_voice_applies_to_all_lines_and_can_regenerate(client, tmp_path):  # noqa: F811
    pid, ids = _ready(client, tmp_path)
    base = f"/api/dub/v2/projects/{pid}"
    with session_scope() as s:
        aarav = s.query(Voice).filter_by(name="Aarav").first().id
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"voice_id": aarav, "regenerate": False}).json()
    assert r["speaker"]["voice"]["name"] == "Aarav" and r["job_id"] is None and r["changed"]
    with session_scope() as s:
        stale = s.query(Segment).filter(Segment.speaker_id == ids[0], Segment.audio_stale.is_(True)).count()
    assert stale > 0  # "audio out of date" until they are made again
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"voice_id": aarav, "regenerate": True}).json()
    assert r["job_id"] and r["count"] > 0 and not r["changed"]


def test_a_plain_auto_cast_clears_an_old_suggestion(client, tmp_path):  # noqa: F811
    pid, ids = _ready(client, tmp_path)
    base = f"/api/dub/v2/projects/{pid}"
    client.post(f"{base}/speakers/auto-voices", json={"propose": True})
    client.post(f"{base}/speakers/auto-voices", json={"speaker_ids": [ids[0]]})
    sp = next(x for x in client.get(f"{base}/speakers").json()["items"] if x["id"] == ids[0])
    assert sp["voice_proposal"] is None


def test_suggestion_equal_to_the_voice_still_remakes_lines_that_play_an_older_voice(client, tmp_path):  # noqa: F811
    """Subandi Video 5: an earlier Pick gave the voice but the audio was never remade (39 lines out of date). A new Pick suggests the
    same voice: 'Use this voice' must stay usable and remake only the lines that do not play it yet."""
    pid, ids = _ready(client, tmp_path)
    base = f"/api/dub/v2/projects/{pid}"
    client.post(f"{base}/speakers/auto-voices", json={})  # the old way: voice given, audio not remade
    with session_scope() as s:
        mine = [x.id for x in s.query(Segment).filter(Segment.speaker_id == ids[0], Segment.translation != "", Segment.kind != "effort_non_speech")]
        stale = s.query(Segment).filter(Segment.id.in_(mine), Segment.audio_stale.is_(True)).count()
    assert stale == len(mine) > 0
    client.post(f"{base}/speakers/auto-voices", json={"propose": True})
    sp = next(x for x in client.get(f"{base}/speakers").json()["items"] if x["id"] == ids[0])
    prop = sp["voice_proposal"]
    assert prop["same_as_current"] and prop["lines_need_audio"] == len(mine)
    est = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"dry_run": True}).json()
    assert est["lines"] == len(mine)
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"regenerate": True}).json()
    assert r["count"] == len(mine) and r["job_id"] and not r["changed"]
    drain()
    client.post(f"{base}/speakers/auto-voices", json={"propose": True})
    sp = next(x for x in client.get(f"{base}/speakers").json()["items"] if x["id"] == ids[0])
    assert sp["voice_proposal"]["same_as_current"] and sp["voice_proposal"]["lines_need_audio"] == 0  # every line plays it now
    assert client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"dry_run": True}).json()["lines"] == 0


def test_different_voices_when_the_current_one_is_already_the_best(client, tmp_path):  # noqa: F811
    """The user did not like a voice, but the app finds it is already the best: asking for a different one suggests the next best
    fitting voice, never the current one, and a voice turned down is not suggested again."""
    pid, ids = _ready(client, tmp_path)
    base = f"/api/dub/v2/projects/{pid}"
    client.post(f"{base}/speakers/auto-voices", json={"speaker_ids": [ids[0]]})  # give the best voice
    r = client.post(f"{base}/speakers/auto-voices", json={"propose": True, "speaker_ids": [ids[0]]}).json()
    assert len(r["items"]) == 1 and r["items"][0]["speaker"]["voice_proposal"]["same_as_current"]
    with session_scope() as s:
        first = s.get(Speaker, ids[0]).voice_id
        other_spk_voice = s.get(Speaker, ids[1]).voice_id
    r = client.post(f"{base}/speakers/auto-voices", json={"propose": True, "speaker_ids": [ids[0]], "different": True}).json()
    prop = r["items"][0]["speaker"]["voice_proposal"]
    assert prop and not prop["same_as_current"] and prop["voice"]["id"] not in (first, other_spk_voice)
    second = prop["voice"]["id"]
    r = client.post(f"{base}/speakers/auto-voices", json={"propose": True, "speaker_ids": [ids[0]], "different": True}).json()
    third = r["items"][0]["speaker"]["voice_proposal"]
    assert third is None or third["voice"]["id"] not in (first, second, other_spk_voice)
    r = client.post(f"{base}/speakers/{ids[0]}/apply-voice", json={"dry_run": True})
    assert r.status_code in (200, 422)
    with session_scope() as s:
        assert s.get(Speaker, ids[0]).voice_id == first  # only suggestions so far: nothing changed
