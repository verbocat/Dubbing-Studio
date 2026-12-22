"""Deep casting: the AI helper listens to the speaker and to the voices, the closest-sounding voice wins, and a test recording
must pass a final listening check before a voice is chosen.

Replays Breaking Bad: a cold, menacing drug dealer got a voice whose labels looked right (villain, gangster, Hindi) but that sounds
light and comic. Fake connectors only: no paid call."""
from pathlib import Path

from app.connectors.fakes import FakeLLM
from app.db.base import session_scope
from app.models import Project, Speaker, Voice
from app.pipeline.steps_media import work
from app.services import voice_audition as aud
from app.services import voice_match as vmatch
from app.storage.local import get_storage
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline
from tests.test_voice_pitch_casting import _lib, _previews

DRAMA = {"content_type": "live_action_drama", "animated": False, "audience": "adults", "genre": "crime_drama",
         "tone": "tense, gritty, serious, threatening", "preferred_use_cases": ["entertainment_tv"], "avoid": ["comic", "cheerful"]}

SERIOUS = {"pitch": 3, "depth": 8, "texture": 7, "age_years": 45, "energy": 4, "seriousness": 9, "menace": 8, "comic": 1, "polish": 3,
           "style": "acting", "timbre": "dark, husky"}
HEARD = {  # how each library voice really sounds (what the AI helper hears in its preview clip)
    "Joker - Gangster Villain Comedy": {"pitch": 6, "depth": 3, "texture": 3, "age_years": 30, "energy": 9, "seriousness": 2, "menace": 3,
                                        "comic": 9, "polish": 5, "style": "comedy"},
    "Grit - Calm Hard Man": {"pitch": 3, "depth": 8, "texture": 6, "age_years": 44, "energy": 4, "seriousness": 9, "menace": 7, "comic": 1,
                             "polish": 3, "style": "acting"},
    "Ravi - Story Reader": {"pitch": 4, "depth": 6, "texture": 2, "age_years": 50, "energy": 3, "seriousness": 7, "menace": 2, "comic": 2,
                            "polish": 9, "style": "narration"},
}
VOICES = [  # (id, name, use case, descriptive, about)
    ("joker", "Joker - Gangster Villain Comedy", "characters_animation", "intense",
     "gangster villain menacing gritty street dark tough character movie dialogue"),
    ("grit", "Grit - Calm Hard Man", "conversational", "calm", "a calm grounded man"),
    ("ravi", "Ravi - Story Reader", "narrative_story", "deep", "storyteller audiobook"),
]


def _setup(s, pid):
    for v in s.query(Voice):
        v.in_account = False  # only the voices made by the test compete
    p = s.get(Project, pid)
    p.settings = {**(p.settings or {}), "content_profile": DRAMA}
    sp = s.query(Speaker).filter_by(project_id=pid).first()
    sp.voice_locked, sp.gender, sp.age, sp.notes = False, "male", "adult", "cold, serious, threatening"
    sp.settings = {**(sp.settings or {}), "profile": {"profession": "drug dealer", "role": "villain", "voice_style": "gritty, menacing"}}
    for o in s.query(Speaker).filter(Speaker.project_id == pid, Speaker.id != sp.id):
        o.voice_locked = True
    for vid, name, uc, de, about in VOICES:
        _lib(s, vid, name, "male", "middle_aged", uc, de, about, f"https://x/{vid}.mp3")
    return p, sp


def _ears(monkeypatch, passes: set[str]):
    heard: list[str] = []
    tests: list[str] = []

    def traits(self, audio_path, about):
        assert Path(audio_path).exists()
        if about["kind"] == "speaker":
            heard.append("speaker")
            return dict(SERIOUS)
        heard.append(about["name"])
        return dict(HEARD[about["name"]])

    def audition(self, original, sample, character, voice, language):
        assert Path(original).exists() and Path(sample).exists()
        assert character["voice_profile"]["menace"] == 8 and language == "hi"
        tests.append(voice["name"])
        ok = voice["name"] in passes
        return {"match": 85 if ok else 40, "pass": ok, "problems": [] if ok else ["too light"], "reason": "ok" if ok else "sounds comic"}

    monkeypatch.setattr(FakeLLM, "voice_traits", traits)
    monkeypatch.setattr(FakeLLM, "audition", audition)
    monkeypatch.setattr(aud, "measured_problems", lambda orig, test, *a: [])  # fake test voices are not real voices to measure
    monkeypatch.setattr(FakeLLM, "adapt_dialogue", lambda self, lines, src, dst, glossary=None: {x["id"]: "यह मेरा इलाका है।" for x in lines})
    return heard, tests


def test_profiles_compare_how_voices_really_sound():
    joker, grit = HEARD["Joker - Gangster Villain Comedy"], HEARD["Grit - Calm Hard Man"]
    assert aud.similarity(SERIOUS, grit) > 0.9 > aud.similarity(SERIOUS, joker)
    bad, why = aud.trait_fit(SERIOUS, joker)
    good, _ = aud.trait_fit(SERIOUS, grit)
    assert good > 0 > bad
    assert any("too comic" in w for w in why) and any("comedy voice" in w for w in why)
    pts, why = aud.trait_fit(SERIOUS, grit, 105.0, 190.0)
    assert any("pitch far from the original" in w for w in why) and pts < good
    assert aud.similarity({}, grit) is None and aud.trait_fit({}, grit) == (0.0, [])


def test_measurements_catch_a_different_voice():
    orig = {"pitch_hz": 115.0, "brightness_hz": 850.0, "noisiness": 0.17}
    assert aud.measured_problems(orig, {"pitch_hz": 125.0, "brightness_hz": 950.0}) == []
    probs = aud.measured_problems(orig, {"pitch_hz": 190.0, "brightness_hz": 1400.0})
    assert len(probs) == 2 and "much higher" in probs[0] and "brighter" in probs[1]
    pts, why = aud.feature_fit(orig, {"brightness_hz": 1500.0, "noisiness": 0.05})
    assert pts < -20 and len(why) == 2


def test_serious_character_gets_the_voice_that_sounds_like_him_and_passes_the_test(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    _previews(monkeypatch, {f"https://x/{vid}.mp3": 120.0 for vid, *_ in VOICES})
    heard, tests = _ears(monkeypatch, passes={"Grit - Calm Hard Man"})
    with session_scope() as s:
        p, sp = _setup(s, pid)
        plain = vmatch.auto_assign(s, p, [sp], dry_run=True)
        assert plain[0]["voice"]["name"].startswith("Joker")  # by its labels alone the comic voice looked best
        res = vmatch.auto_assign(s, p, [sp], deep=True)
        assert res[0]["voice"]["name"].startswith("Grit"), res[0]
        assert res[0]["check"]["passed"] is True and tests == ["Grit - Calm Hard Man"]  # one paid test was enough
        assert any("passed the final listening test" in r for r in res[0]["reasons"])
        assert sp.settings["voice_traits"]["menace"] == 8 and sp.settings["voice_match"]["check"]["passed"]
        assert (s.query(Voice).filter_by(provider_voice_id="joker").one().caps["traits"]["comic"]) == 9
        sample = get_storage().path(work(pid, f"audition/{sp.label}_{s.query(Voice).filter_by(provider_voice_id='grit').one().id}.wav"))
        assert sample.exists()  # the test recording is kept to listen to
        n = len(heard)
        vmatch.auto_assign(s, p, [sp], deep=True)
        assert len(heard) == n  # the speaker and every voice are listened to once, then kept


def test_voices_heard_side_by_side_decide_before_any_paid_test(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    _previews(monkeypatch, {f"https://x/{vid}.mp3": 120.0 for vid, *_ in VOICES})
    _, tests = _ears(monkeypatch, passes={"Ravi - Story Reader"})
    heard: list = []

    def compare(self, original, candidates, character):
        assert Path(original).exists() and all(Path(c["_path"]).exists() for c in candidates)
        heard.append([c["name"] for c in candidates])
        return [{"id": c["id"], "same_voice": 95 if c["name"].startswith("Ravi") else 20, "reason": "x"} for c in candidates]

    monkeypatch.setattr(FakeLLM, "compare_voices", compare)
    monkeypatch.setattr(FakeLLM, "rank_voices", lambda *a: (_ for _ in ()).throw(AssertionError("not asked from descriptions")))
    with session_scope() as s:
        p, sp = _setup(s, pid)
        res = vmatch.auto_assign(s, p, [sp], deep=True)
        assert heard and len(heard[0]) == 3
        assert res[0]["voice"]["name"].startswith("Ravi") and tests == ["Ravi - Story Reader"]
        assert any("heard side by side with the original: 95/100" in r for r in res[0]["reasons"])


def test_no_voice_passes_then_the_closest_is_used_and_flagged(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    _previews(monkeypatch, {f"https://x/{vid}.mp3": 120.0 for vid, *_ in VOICES})
    _, tests = _ears(monkeypatch, passes=set())
    with session_scope() as s:
        p, sp = _setup(s, pid)
        res = vmatch.auto_assign(s, p, [sp], deep=True)
        assert len(tests) == aud.MAX_TESTS  # spending stays small
        assert res[0]["voice"] and res[0]["check"]["passed"] is False
        assert res[0]["reasons"][0].startswith("No voice passed the final listening test")


def test_without_an_opinion_the_casting_is_unchanged(tmp_path, monkeypatch):
    """The AI helper hears nothing (fake connectors, no credit): deep casting changes nothing and records nothing."""
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    _previews(monkeypatch, {f"https://x/{vid}.mp3": 120.0 for vid, *_ in VOICES})
    with session_scope() as s:
        p, sp = _setup(s, pid)
        a = vmatch.auto_assign(s, p, [sp], dry_run=True)
        b = vmatch.auto_assign(s, p, [sp], dry_run=True, deep=True)
        assert a[0]["voice"] == b[0]["voice"] and b[0]["check"] is None
        assert "voice_traits" not in (sp.settings or {})
