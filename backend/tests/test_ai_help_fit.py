"""AI Help (Shorten / Lengthen / Rephrase) must give text that fits the line's time slot, and "Use this" must never cost anything."""
from app.api.segments import ai_window
from app.db.base import SessionLocal
from app.models import Segment
from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401


def test_window_fills_the_slot_or_moves_clearly():
    assert ai_window("lengthen", 6500, 4500) == (5850, 6500)  # the user's case: a 6.5 s slot with 4.5 s of text
    assert ai_window("shorten", 4000, 5000) == (3600, 4000)
    lo, hi = ai_window("lengthen", 4000, 3900)  # already fills the slot: just clearly longer
    assert lo > 3900 and hi > lo
    lo, hi = ai_window("shorten", 4000, 3000)  # already fits: just clearly shorter
    assert hi < 3000 and lo < hi
    lo, hi = ai_window("rephrase", 4000, 3000)
    assert lo < 3000 < hi <= 4000


def _setup(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    base = f"/api/dub/v2/projects/{pid}/segments"
    seg = max(client.get(base).json()["items"], key=lambda x: len(x["translation"]))
    return pid, base, seg


def test_lengthen_asks_again_with_numbers_until_an_option_fills_the_slot(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.fakes import FakeLLM

    pid, base, seg = _setup(client, tmp_path)
    # make the slot clearly longer than the line, like the 6.5 s slot with 4.5 s of text
    with SessionLocal() as db:
        s = db.get(Segment, seg["id"])
        s.end_ms = s.start_ms + 2 * max(1000, s.end_ms - s.start_ms)
        db.commit()
    seg = client.get(f"{base}/{seg['id']}").json()
    text, slot = seg["translation"], seg["fit"]["slot_ms"]
    cps = seg["fit"]["cps"]
    need = int(slot / 1000 * cps)  # characters that fill the slot
    calls = []

    def fake(self, t, target, lang, mode="shorten", tone="", context=None, glossary=None, n=1, hint=""):
        calls.append((mode, target, hint))
        if len(calls) == 1:  # first answer: only a little longer, the bug the user saw
            return [t + " हाँ", t + " अच्छा"]
        pad = " बिल्कुल ठीक"
        out = t
        while len(out) < int(need * 0.95):
            out += pad
        return [out[: need]]

    monkeypatch.setattr(FakeLLM, "shorten", fake)
    r = client.post(f"{base}/{seg['id']}/script/suggest", json={"mode": "lengthen"}).json()
    lo, hi = r["target_ms"]
    assert lo >= slot * 0.89 and hi == slot
    assert len(calls) == 2, "the AI is asked once more, with how far off it was"
    assert "characters" in calls[0][2] and "seconds" in calls[0][2]
    assert "Your last options had" in calls[1][2]
    best = r["options"][0]
    assert best["fits"] and lo <= best["est_ms"] <= hi and best["pct"] >= 89
    assert all(o["est_ms"] > r["now_ms"] for o in r["options"])  # never a shorter 'lengthen'
    assert r["message"] == "" and r["note"] == ""

    # "Use this": the text goes into the line and its fit bar follows, with no voice job (no cost)
    jobs_before = len(client.get(f"/api/dub/v2/projects/{pid}/jobs").json().get("items", []))
    out = client.post(f"{base}/{seg['id']}/script/apply", json={"text": best["text"], "revision": seg["revision"], "regenerate": False}).json()
    assert out["translation"] == best["text"] and "job_id" not in out
    assert abs(out["fit"]["est_ms"] - best["est_ms"]) < 50 and out["audio_stale"]  # the bar now shows the new text's length
    assert len(client.get(f"/api/dub/v2/projects/{pid}/jobs").json().get("items", [])) == jobs_before

    # "Use and regenerate" does both in one step: a voice job is queued for this line
    seg = client.get(f"{base}/{seg['id']}").json()
    out = client.post(f"{base}/{seg['id']}/script/apply", json={"text": text, "revision": seg["revision"], "regenerate": True}).json()
    assert out["translation"] == text and out["job_id"]


def test_closest_options_come_with_a_note_when_none_fits(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.fakes import FakeLLM

    pid, base, seg = _setup(client, tmp_path)
    with SessionLocal() as db:
        s = db.get(Segment, seg["id"])
        s.end_ms = s.start_ms + 3 * max(1000, s.end_ms - s.start_ms)
        db.commit()
    calls = []

    def fake(self, t, *a, **k):
        calls.append(1)
        return [t + " हाँ" * len(calls)]

    monkeypatch.setattr(FakeLLM, "shorten", fake)
    r = client.post(f"{base}/{seg['id']}/script/suggest", json={"mode": "lengthen"}).json()
    assert len(calls) == 3, "at most three calls"
    assert r["options"] and not any(o["fits"] for o in r["options"])
    assert r["note"] and r["message"] == ""
    assert r["options"][0]["est_ms"] >= r["options"][-1]["est_ms"]  # the closest to the slot comes first
