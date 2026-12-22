"""Dub lines that keep their meaning and stay in sync with the original (CEO review, Dec 17).

What went wrong on the real projects ("Subandi Video 5(engine)", "breaking bad"):
1. The dubbing engine sized each line for natural human speech (Hindi ~6.4 syllables/s), but the voices speak
   ~3.7-5 syllables/s, so lines came out too long.
2. The studio then "shortened" them with an AI call that never saw the original line, up to 3 times in a row on its
   own output: 20 of 37 lines lost meaning ("Today we shall learn ..." -> "Sit quietly! Learn letter writing!").
3. The shortened lines ended long before the mouth stopped, and lines where the actor pauses were dubbed in one
   breath, so the picture and the voice drifted apart.
All fakes here: nothing is called or paid for.
"""
import numpy as np

from app.audio import phrase_align as pa
from app.connectors.real.centroid_dub import CentroidDubEngine
from app.db.base import session_scope
from app.models import Project, Segment, Speaker, Voice
from app.pipeline import steps_audio, steps_text
from app.services import tts as tsvc
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline

SR = 48000


def _tone(ms, f=220.0):
    t = np.arange(int(SR * ms / 1000)) / SR
    return (0.3 * np.sin(2 * np.pi * f * t)).astype(np.float32)[:, None]


def _silence(ms):
    return np.zeros((int(SR * ms / 1000), 1), dtype=np.float32)


def _slow(x, f):  # stand-in for ffmpeg atempo: f < 1 makes the clip longer
    n = int(round(len(x) / f))
    idx = np.minimum((np.arange(n) * f).astype(int), len(x) - 1)
    return x[idx]


def _words(spans, start=10_000):
    return [{"text": f"w{i}", "start_ms": start + a, "end_ms": start + b} for i, (a, b) in enumerate(spans)]


def test_phrases_split_at_pauses():
    w = _words([(0, 300), (350, 700), (1900, 2300), (2350, 2600), (3800, 4400)])
    assert pa.phrases(w, 10_000, 4500) == [(0, 700), (1900, 2600), (3800, 4400)]


def test_parts_start_with_the_original_phrases():
    # original: three phrases with long pauses; dub: three parts said in one breath with short natural breaks
    w = _words([(0, 700), (1900, 2600), (3800, 4400)])
    dub = np.concatenate([_tone(600), _silence(200), _tone(600), _silence(200), _tone(550)])
    y, info = pa.align(dub, w, 10_000, 4500, _slow)
    assert info["mode"] == "phrases" and info["parts"] == 3
    assert len(y) <= SR * 4.5  # never longer than the slot
    hop = SR // 100  # 10 ms frames
    n = len(y) // hop
    loud = np.sqrt((y[:n * hop, 0].reshape(n, hop) ** 2).mean(axis=1)) > 0.05
    onsets = sorted(i * 10 for i in range(n) if loud[i] and (i == 0 or not loud[i - 1]))
    # each part starts within 150 ms of its phrase (the last may be pulled a little earlier to end inside the slot)
    assert abs(onsets[0] - 0) <= 30 and abs(onsets[1] - 1900) <= 150 and abs(onsets[2] - 3800) <= 300


def test_short_line_is_slowed_gently_never_much():
    w = _words([(0, 3000)])
    dub = _tone(1500)  # half the time the mouth moves
    seen = []
    y, info = pa.align(dub, w, 10_000, 3000, lambda x, f: seen.append(f) or _slow(x, f))
    assert info["mode"] == "whole" and seen and min(seen) >= pa.MIN_TEMPO
    assert len(y) > len(dub)


def test_nothing_changes_when_the_dub_already_fits():
    w = _words([(0, 2000)])
    y, info = pa.align(_tone(1950), w, 10_000, 2000, _slow)
    assert y is None
    y, info = pa.align(_tone(1000), [], 10_000, 2000, _slow)  # no word timings: whole slot is the phrase
    assert y is not None and info["mode"] == "whole"


class _LLM:
    name = "fake"

    def __init__(self, opts):
        self.opts, self.calls = opts, []

    def shorten(self, text, target_chars, language, mode="shorten", tone="", context=None, glossary=None, n=1, hint="", source=""):
        self.calls.append({"text": text, "target": target_chars, "n": n, "source": source, "context": context})
        return list(self.opts)


def _seg(**kw):
    s = Segment(id="s1", project_id="p", start_ms=0, end_ms=3000, text="Today we shall learn the basics of letter writing.",
                translation="आज की कक्षा में हम पत्र लिखने के तरीके सीखेंगे।", kind="dialogue")
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_shorter_line_prefers_the_engines_own_alternates(monkeypatch):
    monkeypatch.setattr(steps_text, "run_connector", lambda c, op, fn, **kw: fn())
    s = _seg(fit={"adapt": {"alternates": ["आज हम पत्र लिखना सीखेंगे।", "आज हम पत्र लेखन के मूल नियम सीखेंगे।"]}})
    llm = _LLM(["चुपचाप बैठो!"])
    p = Project(id="p", name="x", owner_id="u", dub_lang="hi", glossary=[])
    got = steps_text.shorter_line(p, s, [s], llm, 40, "strict, frustrated", None)
    assert got == "आज हम पत्र लेखन के मूल नियम सीखेंगे।"  # the longest faithful one that fits
    assert llm.calls == []  # free: no AI call


def test_ai_shortening_sees_the_original_and_keeps_the_most(monkeypatch):
    monkeypatch.setattr(steps_text, "run_connector", lambda c, op, fn, **kw: fn())
    s = _seg(fit={})
    llm = _LLM(["पत्र सीखो!", "आज हम पत्र लिखना सीखेंगे।", "आज की कक्षा में पत्र लिखना सीखेंगे।"])
    p = Project(id="p", name="x", owner_id="u", dub_lang="hi", glossary=[])
    got = steps_text.shorter_line(p, s, [s], llm, 33, "strict", None)
    assert llm.calls[0]["source"] == s.text and llm.calls[0]["n"] == 3
    assert got == "आज की कक्षा में पत्र लिखना सीखेंगे।"  # the fullest option that fits; "पत्र सीखो!" loses too much


def test_never_cuts_away_most_of_the_line(monkeypatch):
    monkeypatch.setattr(steps_text, "run_connector", lambda c, op, fn, **kw: fn())
    s = _seg(fit={})
    llm = _LLM(["पत्र सीखो!"])
    p = Project(id="p", name="x", owner_id="u", dub_lang="hi", glossary=[])
    assert steps_text.shorter_line(p, s, [s], llm, 10, "strict", None) is None  # flagged for a person instead
    assert llm.calls == []
    assert steps_text.shorter_line(p, s, [s], llm, 33, "strict", None) is None  # the only option is far too short


def test_voice_speed_in_syllables():
    v = Voice(id="v", provider="x", provider_voice_id="x", name="x", caps={}, cps=0.0)
    first = tsvc.sps_for(v, "hi")
    assert 3.5 <= first <= 6.0  # a first guess in the range Hindi voices really speak, not natural-talk 6.4
    tsvc.calibrate(v, "मैं तो अपनी दादी के साथ ही रहता हूँ। उन्हें सब पता है।", 4000, "hi")
    got = v.caps["sps_by_lang"]["hi"]
    assert 3.0 <= got <= 6.0 and tsvc.sps_for(v, "hi") == got
    tsvc.calibrate(v, "मैं तो अपनी दादी के साथ ही रहता हूँ। उन्हें सब पता है।", 3200, "hi", rate=1.25)
    assert abs(v.caps["sps_by_lang"]["hi"] - got) < 0.5  # a sped-up clip counts at normal speed


def test_engine_gets_each_voices_real_speed(monkeypatch, tmp_path):
    monkeypatch.setenv("CENTROID_DUB_URL", "http://centroid.test")
    monkeypatch.setenv("CENTROID_DUB_KEY", "studio-key-0123456789abcdef")
    seen = []
    monkeypatch.setattr(CentroidDubEngine, "_post", lambda self, body: seen.append(body) or {"lines": []})
    pid = make_project(tmp_path, "ai_only", settings={"dub_engine": "centroid_dub"})
    status, _ = run_pipeline(pid)
    assert status == "done" and seen
    with session_scope() as db:
        voiced = {x.id for x in db.query(Segment).filter_by(project_id=pid)
                  if tsvc.voice_for(db, x, db.get(Speaker, x.speaker_id) if x.speaker_id else None)}
    rates = {l["id"]: l.get("syllables_per_sec") for l in seen[0]["lines"]}
    assert voiced and all(rates.get(i) and 1.0 <= rates[i] <= 15.0 for i in voiced if i in rates)


def test_pipeline_places_lines_and_can_be_switched_off(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    status, _ = run_pipeline(pid)
    assert status == "done"
    with session_scope() as db:
        segs = [x for x in db.query(Segment).filter_by(project_id=pid) if x.kind == "dialogue" and x.active_audio_id]
        assert segs and all((x.fit or {}).get("lip_sync", {}).get("v") == steps_audio.LIP_SYNC for x in segs)
    pid2 = make_project(tmp_path, "ai_only", settings={"lip_sync": False})
    status, _ = run_pipeline(pid2)
    with session_scope() as db:
        assert all("lip_sync" not in (x.fit or {}) for x in db.query(Segment).filter_by(project_id=pid2))


def test_early_ending_line_starts_a_little_later_to_end_in_sync():
    # mouth moves 0-3000 ms; the dub (already as slow as allowed) lasts 2300 ms: it would end 0.7 s early
    w = _words([(0, 3000)])
    y, info = pa.align(_tone(2300), w, 10_000, 3200, lambda x, f: x)  # tempo change refused: only the shift can help
    assert info.get("late_start_ms", 0) > 0 and info["start_gap_ms"] <= pa.LATE_START_MS + 30
    assert abs(info["end_gap_ms"]) <= pa.SYNC_MS and info["in_sync"]
    assert len(y) <= SR * 3.2


def test_sync_gaps_are_recorded_even_when_nothing_moves():
    w = _words([(0, 2000)])
    y, info = pa.align(_tone(1950), w, 10_000, 2000, _slow)
    assert y is None and info["in_sync"] and abs(info["end_gap_ms"]) <= 100


def test_a_dub_may_run_on_by_half_a_second_at_most():
    from app.pipeline import steps_audio, timing
    assert steps_audio.MAX_LATE_MS <= 500
    # 800 ms over with 2 s of silence after it: before, it simply ran on; now it is shortened (or flagged)
    d = timing.decide(2800, 2000, min(2000, steps_audio.MAX_LATE_MS), supports_rate=True, rate_done=True, tempo_done=True)
    assert d.action == "shorten"
    d = timing.decide(2300, 2000, min(2000, steps_audio.MAX_LATE_MS), supports_rate=True, rate_done=True, tempo_done=True)
    assert d.action == "borrow"


# ------------------------------------------------------------------ pace (the voice's own speaking speed)
def test_pace_is_chosen_so_the_dub_ends_with_the_original():
    assert tsvc.pace_to_fit(3300, 5000) == tsvc.PACE_MIN          # far too short: as slow as still sounds natural
    assert tsvc.pace_to_fit(4500, 5000) == 0.9                    # a bit short: a bit slower
    assert tsvc.pace_to_fit(5500, 5000) == 1.1                    # a bit long: a bit faster
    assert tsvc.pace_to_fit(9000, 5000) == tsvc.PACE_MAX          # far too long: capped (the text step handles the rest)
    assert 0.8 <= tsvc.PACE_MIN < 1 < tsvc.PACE_MAX <= 1.2


def test_auto_pace_respects_a_speed_the_person_set():
    v = Voice(id="v", provider="x", provider_voice_id="x", name="x", caps={"sps_by_lang": {"hi": 4.5}}, cps=0.0)
    s = Segment(id="a", project_id="p", start_ms=0, end_ms=5000, kind="dialogue", text="x",
                translation="उफ़! तो फिर जिससे भी बात करनी हो, उसे पत्र लिख लो।",
                words=[{"text": "Argh.", "start_ms": 0, "end_ms": 600}, {"text": "to.", "start_ms": 4800, "end_ms": 5000}], speed=1.0)
    pace = tsvc.auto_pace(s, v, "hi")
    pred = tsvc.predict_ms(v, s.translation, "hi")
    assert pred < 5000 and pace < 1.0                               # predicted short: asked to speak slower
    assert abs(tsvc.predict_ms(v, s.translation, "hi", pace) - 5000) < abs(pred - 5000)
    s.speed = 1.1
    assert tsvc.auto_pace(s, v, "hi") == 1.1                        # a person's choice wins


def test_pipeline_regenerates_a_short_line_at_a_slower_pace(tmp_path):
    from app.connectors import registry

    registry.set_extra("tts", cps=30.0)  # the fake voice speaks far faster than the original actors
    pid = make_project(tmp_path, "ai_only")
    status, _ = run_pipeline(pid)
    assert status == "done"
    with session_scope() as db:
        from app.models import SegmentAudio

        segs = [x for x in db.query(Segment).filter_by(project_id=pid) if x.kind == "dialogue" and x.active_audio_id]
        rates = []
        for x in segs:
            a = db.get(SegmentAudio, x.active_audio_id)
            src = db.get(SegmentAudio, (a.meta or {}).get("lip_sync_from") or a.id)
            rates.append(float((src.meta or {}).get("rate") or 1.0))
        assert any(r < 1.0 for r in rates) and all(r >= tsvc.PACE_MIN - 1e-6 for r in rates)


def test_out_of_sync_line_is_not_green():
    from app.api.segments import fit_info

    s = Segment(id="a", project_id="p", start_ms=0, end_ms=5000, kind="dialogue", text="x", translation="y",
                fit={"measured_ms": 4100, "final_ms": 4100, "lip_sync": {"in_sync": False, "start_gap_ms": 300, "end_gap_ms": -990}})
    info = fit_info(s, None, "hi")
    assert info["band"] != "green" and info["sync"]["in_sync"] is False
    s.fit = {"measured_ms": 4900, "final_ms": 4900, "lip_sync": {"in_sync": True, "start_gap_ms": 0, "end_gap_ms": -100}}
    assert fit_info(s, None, "hi")["band"] == "green"


def test_a_glitched_take_is_made_again_once(tmp_path):
    from app.connectors import registry

    registry.set_extra("tts", mode="wrong_length", stretch=6.0)  # every take far too long, like a glitch
    pid = make_project(tmp_path, "ai_only")
    status, _ = run_pipeline(pid)
    assert status == "done"
    with session_scope() as db:
        from app.models import Take

        segs = [x for x in db.query(Segment).filter_by(project_id=pid) if x.kind == "dialogue"]
        labels = [t.label for x in segs for t in db.query(Take).filter_by(segment_id=x.id)]
        assert "new take" in labels
        # still too long after the new take: flagged, never silently shown as fine
        assert any(x.status == "needs_review" for x in segs)


def test_qc_flags_a_line_out_of_lip_sync(tmp_path):
    from app.qc import engine as qc

    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as db:
        p = db.get(Project, pid)
        s = db.query(Segment).filter_by(project_id=pid, kind="dialogue").first()
        s.fit = {"measured_ms": s.dur_ms - 900, "final_ms": s.dur_ms - 900,
                 "lip_sync": {"in_sync": False, "start_gap_ms": 300, "end_gap_ms": -990}}
        issues = qc.check_segments(db, p, [s], "premix", {})
        hit = [i for i in issues if i.check == "lip_sync"]
        assert hit and hit[0].severity == "major" and "ends 1.0 s before" in hit[0].message
