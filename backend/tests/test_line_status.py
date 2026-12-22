"""Line tags follow the real work (translating / making audio), and Undo can put an earlier take back for free."""
from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401

API = "/api/dub/v2/projects"


def _ready(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"{API}/{pid}/jobs", json={})
    drain()
    return pid


def test_a_line_shows_generating_voice_until_its_new_audio_is_ready(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    segs = client.get(f"{API}/{pid}/segments").json()["items"]
    seg, other = segs[0], segs[1]
    assert seg["activity"] == "" and seg["has_audio"]
    client.post(f"{API}/{pid}/segments/{seg['id']}/regenerate")
    now = {s["id"]: s for s in client.get(f"{API}/{pid}/segments").json()["items"]}
    assert now[seg["id"]]["activity"] == "voicing"
    assert now[other["id"]]["activity"] == ""  # only the line being regenerated
    # a text edit that also asks for new audio says so at once in its reply
    out = client.patch(f"{API}/{pid}/segments/{other['id']}", json={"translation": other["translation"] + " जी", "regenerate": True}).json()
    assert out["activity"] == "voicing"
    drain()
    after = {s["id"]: s for s in client.get(f"{API}/{pid}/segments").json()["items"]}
    assert after[seg["id"]]["activity"] == "" and after[seg["id"]]["audio_stale"] is False
    assert after[seg["id"]]["active_audio_id"] != seg["active_audio_id"]


def test_retranslating_a_speaker_marks_their_lines_translating(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.jobs.queue import get_queue
    from app.models import Segment

    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    with session_scope() as s:
        row = s.get(Segment, seg["id"])
        row.translation, row.status, row.audio_stale, row.active_audio_id = "", "draft", True, None
        get_queue().enqueue(s, pid, {"from_step": "translate", "force": True}, None)
    out = client.get(f"{API}/{pid}/segments/{seg['id']}").json()
    assert out["activity"] == "translating"
    drain()
    assert client.get(f"{API}/{pid}/segments/{seg['id']}").json()["activity"] == ""


def test_an_earlier_take_can_be_put_back_and_kept_out_of_date(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    old = seg["active_audio_id"]
    client.post(f"{API}/{pid}/segments/{seg['id']}/regenerate")
    drain()
    new = client.get(f"{API}/{pid}/segments/{seg['id']}").json()["active_audio_id"]
    assert new != old
    back = client.post(f"{API}/{pid}/segments/{seg['id']}/takes/{old}/activate", json={}).json()
    assert back["active_audio_id"] == old and back["audio_stale"] is False
    kept = client.post(f"{API}/{pid}/segments/{seg['id']}/takes/{new}/activate", json={"stale": True}).json()
    assert kept["active_audio_id"] == new and kept["audio_stale"] is True
    # the old call without a body still works
    assert client.post(f"{API}/{pid}/segments/{seg['id']}/takes/{old}/activate").status_code == 200
