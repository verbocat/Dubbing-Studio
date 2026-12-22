"""Lip sync and delivery (2026-12-21): pause marks where the actor pauses, a fuller faithful line when the dub ends far
too early, and the Pace bug (the bar jumped to a text estimate on a delivery change and never came back). Fakes only."""
from app.models import Project, Segment
from app.pipeline import steps_text
from app.services.pauses import long_pauses, mark_pauses
from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401

API = "/api/dub/v2/projects"


def _w(*spans):
    return [{"text": t, "start_ms": a, "end_ms": b} for t, a, b in spans]


# ----------------------------------------------------------------------------- pause marks
def test_pause_mark_goes_where_the_actor_pauses():
    words = _w(("It's", 0, 80), ("your", 140, 300), ("meeting.", 360, 800), ("Why", 1820, 1880), ("don't", 1920, 2000),
               ("you", 2040, 2120), ("start", 2200, 2440), ("talking?", 2520, 3020))
    assert long_pauses(words) == [(2, 1020)]
    # the comma (often no audible break in a voice take) becomes the pause mark
    assert mark_pauses("मीटिंग तुम्हारी है, बोलो क्या चाहते हो?", words, "en", "hi") == "मीटिंग तुम्हारी है... बोलो क्या चाहते हो?"
    # a sentence end is a pause already: nothing added
    assert mark_pauses("मीटिंग तुम्हारी है। बोलो क्या चाहते हो?", words, "en", "hi") == "मीटिंग तुम्हारी है। बोलो क्या चाहते हो?"


def test_no_pause_no_change_and_never_inside_a_phrase():
    flat = _w(("Let", 0, 200), ("me", 220, 300), ("get", 320, 500), ("this", 520, 700), ("straight", 720, 1100))
    assert mark_pauses("मुझे ये साफ़ समझने दो", flat, "en", "hi") == "मुझे ये साफ़ समझने दो"
    # a short pause with no punctuation nearby is not worth splitting a phrase ("तुम... हो")
    w = _w(("So", 0, 200), ("you", 300, 500), ("must", 1100, 1300), ("be", 1350, 1500), ("his", 1550, 1700), ("father", 1750, 2100))
    assert mark_pauses("तो तुम हो उसके बाप", w, "en", "hi") == "तो तुम हो उसके बाप"


def test_unspaced_scripts_use_their_own_punctuation():
    words = _w(("Hello", 0, 400), ("there.", 450, 800), ("How", 1800, 1950), ("are", 2000, 2100), ("you?", 2150, 2500))
    assert mark_pauses("你好，你好吗？", words, "en", "zh") == "你好...你好吗？"


# ----------------------------------------------------------------------------- a fuller, faithful line
class _LLM:
    def __init__(self, opts):
        self.opts, self.calls = opts, []

    def shorten(self, text, target, lang, mode, *a, **kw):
        self.calls.append((mode, kw.get("source")))
        return self.opts


def _seg(fit=None, tr="मीटिंग तुम्हारी है, बोलो क्या चाहते हो?"):
    return Segment(id="s", project_id="p", idx=0, start_ms=0, end_ms=4600, kind="dialogue", translation=tr,
                   text="It's your meeting. Why don't you start talking and tell me what you want?", fit=fit or {})


def test_longer_line_prefers_the_engines_fuller_alternate(monkeypatch):
    monkeypatch.setattr(steps_text, "run_connector", lambda c, op, fn, **kw: fn())
    alt = "ये तुम्हारी ही मीटिंग है। तुम ही बात शुरू करो और बताओ क्या चाहिए?"
    s = _seg({"adapt": {"alternates": [alt, "छोटा"]}})
    llm = _LLM(["x"])
    p = Project(id="p", name="x", owner_id="u", dub_lang="hi", glossary=[])
    assert steps_text.longer_line(p, s, [s], llm, 60, 90, "", None) == alt
    assert llm.calls == []  # free: no AI call


def test_longer_line_asks_the_ai_with_the_original_and_respects_the_maximum(monkeypatch):
    monkeypatch.setattr(steps_text, "run_connector", lambda c, op, fn, **kw: fn())
    s = _seg()
    good = "ये मीटिंग तुम्हारी है, तो तुम ही बात शुरू करो और बताओ क्या चाहते हो?"
    llm = _LLM(["ये मीटिंग तुम्हारी है, बोलो क्या चाहते हो?", good, good + " " + "बहुत लंबा " * 10])
    p = Project(id="p", name="x", owner_id="u", dub_lang="hi", glossary=[])
    assert steps_text.longer_line(p, s, [s], llm, 62, 80, "", None) == good
    assert llm.calls == [("lengthen", s.text)]  # anchored to the original line
    # nothing clearly longer: no change (a new take would cost money for nothing)
    assert steps_text.longer_line(p, s, [s], _LLM(["मीटिंग तुम्हारी है, बोलो क्या चाहते हो ना?"]), 62, 80, "", None) is None


# ----------------------------------------------------------------------------- the Pace bug
def _ready(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"{API}/{pid}/jobs", json={})
    drain()
    return pid


def test_pace_change_keeps_the_bar_and_setting_it_back_clears_out_of_date(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = next(x for x in client.get(f"{API}/{pid}/segments").json()["items"] if x["kind"] == "dialogue" and x["has_audio"])
    sid, bar0, status0 = seg["id"], seg["fit"]["shown_ms"], seg["status"]
    assert not seg["audio_stale"] and bar0 > 0
    d = dict(seg["delivery"] or {})
    out = client.patch(f"{API}/{pid}/segments/{sid}", json={"delivery": {**d, "pace": "slow"}, "revision": seg["revision"]}).json()
    assert out["audio_stale"] is True
    assert out["fit"]["shown_ms"] == bar0  # no jump: nothing was regenerated
    out = client.patch(f"{API}/{pid}/segments/{sid}", json={"delivery": {**d, "pace": d.get("pace") or "normal"}, "revision": out["revision"]}).json()
    assert out["audio_stale"] is False  # back to what the audio was made with
    assert out["fit"]["shown_ms"] == bar0 and out["status"] == status0


def test_text_change_and_back_also_restores(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = next(x for x in client.get(f"{API}/{pid}/segments").json()["items"] if x["kind"] == "dialogue" and x["has_audio"])
    sid, t0, bar0 = seg["id"], seg["translation"], seg["fit"]["shown_ms"]
    out = client.patch(f"{API}/{pid}/segments/{sid}", json={"translation": t0 + " और", "revision": seg["revision"]}).json()
    assert out["audio_stale"] is True
    out = client.patch(f"{API}/{pid}/segments/{sid}", json={"translation": t0, "revision": out["revision"]}).json()
    assert out["audio_stale"] is False and out["fit"]["shown_ms"] == bar0
