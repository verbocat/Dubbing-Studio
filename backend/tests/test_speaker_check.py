"""Speaker profiling checks and casting fixes from the Dec 21 review (no network, no paid call):

- shouting raises the measured pitch, so the speaker's natural (base) pitch is compared with calm library samples;
- a scream or one short line is too little to measure: no pitch or brightness penalty from it;
- a cartoon's made-up pitch (Subandi's grown-up teacher at about 250 Hz) is never compared with a voice's pitch;
- the sample sent to the AI helper skips words another speaker talks over and sound tags;
- two people joined into one speaker are flagged, a man shouting is not;
- two speakers never get the same voice actor under two names; a child voice titled as one wins for a child;
- a grown-up never earns "tone fits" for child words.
"""
import numpy as np
import soundfile as sf

from app.connectors.base import AudioEvent, Word
from app.models import Voice
from app.services import speaker_check as sc
from app.services import voice_audition as aud
from app.services import voice_match as vm


def _tone(path, hz, s=3.0, amp=0.3, sr=16000):
    t = np.arange(int(s * sr)) / sr
    x = amp * (np.sin(2 * np.pi * hz * t) + 0.5 * np.sin(4 * np.pi * hz * t) + 0.25 * np.sin(6 * np.pi * hz * t))
    sf.write(path, x.astype(np.float32), sr)


def test_base_pitch_and_voiced_time_are_measured(tmp_path):
    from app.audio.pitch import voice_features

    f = tmp_path / "a.wav"
    _tone(f, 120)
    m = voice_features(str(f))
    assert 110 < m["base_pitch_hz"] <= m["pitch_hz"] < 130
    assert m["voiced_s"] > 1.5


def test_natural_pitch_ignores_shouting_and_too_little_voice():
    shouting = {"pitch_hz": 230.0, "base_pitch_hz": 134.0, "voiced_s": 14.0}  # Breaking Bad: calm 130 Hz, shouts at 290 Hz
    assert 140 < aud.natural_pitch(shouting) < 150
    assert aud.natural_pitch({"pitch_hz": 120.0, "base_pitch_hz": 110.0, "voiced_s": 9.0}) == 120.0
    assert aud.natural_pitch({"pitch_hz": 432.0, "base_pitch_hz": 400.0, "voiced_s": 0.8}) is None  # one scream
    assert aud.natural_pitch({"pitch_hz": 120.0}) == 120.0  # older measurements without the new numbers still count


def test_final_check_allows_the_originals_own_range():
    orig = {"pitch_hz": 230.0, "base_pitch_hz": 134.0, "brightness_hz": 1100.0, "voiced_s": 14.0}
    assert aud.measured_problems(orig, {"pitch_hz": 150.0, "brightness_hz": 1200.0, "voiced_s": 8.0}) == []  # was "much lower"
    assert aud.measured_problems(orig, {"pitch_hz": 95.0, "brightness_hz": 1200.0, "voiced_s": 8.0})  # far under the calm voice
    assert aud.measured_problems({"pitch_hz": 432.0, "voiced_s": 0.8}, {"pitch_hz": 140.0, "voiced_s": 8.0}) == []  # nothing to judge
    cartoon = {"pitch_hz": 258.0, "base_pitch_hz": 212.0, "brightness_hz": 1800.0, "voiced_s": 12.0}
    assert aud.measured_problems(cartoon, {"pitch_hz": 131.0, "brightness_hz": 1100.0, "voiced_s": 8.0}, stylised_pitch=True) == []
    assert aud.measured_problems(cartoon, {"pitch_hz": 131.0, "brightness_hz": 1100.0, "voiced_s": 8.0})


def test_clean_words_skip_overlaps_and_sound_tags():
    w = [Word(text="hi", start_ms=0, end_ms=500, speaker="a"), Word(text="no", start_ms=400, end_ms=900, speaker="b"),
         Word(text="ok", start_ms=1000, end_ms=1500, speaker="a"), Word(text="haha", start_ms=2000, end_ms=2600, speaker="a")]
    got = sc.clean_words(w, "a", [AudioEvent(label="[laughs]", start_ms=1900, end_ms=3000)])
    assert [x.text for x in got] == ["ok"]
    only = [Word(text="x", start_ms=0, end_ms=500, speaker="a"), Word(text="y", start_ms=100, end_ms=600, speaker="b")]
    assert [x.text for x in sc.clean_words(only, "a")] == ["x"]  # nothing clean: all their words rather than none


def test_two_voices_flagged_but_not_a_man_shouting():
    man_and_woman = [{"start_ms": i * 2000, "end_ms": i * 2000 + 1500, "pitch_hz": hz, "db": -25.0}
                     for i, hz in enumerate([118, 125, 121, 215, 224, 230])]
    tv = sc.two_voices(man_and_woman)
    assert tv and tv["low_hz"] < 130 and tv["high_hz"] > 210
    shouting = [{"start_ms": i * 2000, "end_ms": i * 2000 + 1500, "pitch_hz": hz, "db": db}
                for i, (hz, db) in enumerate([(130, -30), (129, -31), (140, -29), (276, -24), (291, -25), (269, -24)])]
    assert sc.two_voices(shouting) is None
    one = [{"start_ms": i * 2000, "end_ms": i * 2000 + 1500, "pitch_hz": hz, "db": -25.0} for i, hz in enumerate([120, 130, 140, 150])]
    assert sc.two_voices(one) is None


def test_profile_checks_live_action_only():
    assert sc.profile_checks("male", "adult", 225.0, stylised=False)
    assert sc.profile_checks("male", "adult", 225.0, stylised=True) == []  # a cartoon teacher may be voiced high
    assert sc.profile_checks("female", "adult", 120.0, stylised=False)
    assert sc.profile_checks("male", "child", 150.0, stylised=False)
    assert sc.profile_checks("male", "adult", 130.0, stylised=False) == []


def _v(id_, name, pitch=None, ws="ed9b05e6324c457685490352e9a1ec90", traits=None):
    caps = {"pitch_hz": pitch} if pitch else {}
    if traits:
        caps["traits"] = traits
    return Voice(id=id_, provider="elevenlabs", name=name, gender="male", age="middle_aged", accent="indian", caps=caps, languages=["hi"],
                 preview_url=f"https://storage.googleapis.com/eleven-public-prod/database/workspace/{ws}/voices/{id_}/x.mp3" if ws else "")


def test_same_voice_actor_is_not_given_to_two_speakers():
    teacher = _v("v1", "Vedish - Expressive, Clear and Dramatic")
    other = [(_v("v2", "Vedish - Deep and Authoritative"), 200.0, []), (_v("v3", "Raghav - Calm"), 180.0, [])]
    got = vm.contrast(other, {"s1": ("Speaker 1", teacher)})
    assert got[0][0].id == "v3" and "same voice actor as Speaker 1" in got[1][2]
    # two different men called Amit publish from different library accounts: not the same actor
    a = _v("a1", "Amit - Children Cartoon Character", ws="ed9b05e6324c457685490352e9a1ec90")
    b = _v("a2", "Amit - Chill", ws="1fd12a350e824b01b22b4f471881cc7d")
    assert not vm.same_actor(a, b)
    assert vm.voice_family(_v("x", "Vedish – Breaking News Narrator")) == "vedish"


def test_voices_heard_as_nearly_the_same_lose_points():
    heard = {"pitch": 3, "depth": 8, "texture": 6, "age_years": 40, "energy": 6, "seriousness": 8, "menace": 7, "comic": 1}
    a = _v("b1", "Bunty - Angry Young Man", 141.6, traits=heard)
    b = _v("r1", "Rakshit - Angry & Intense Movie Actor", 136.8, traits=heard)
    got = vm.contrast([(a, 100.0, [])], {"s1": ("Speaker 1", b)})
    assert got[0][1] == 85.0 and "sounds close to Speaker 1's voice" in got[0][2]


def test_child_title_and_grown_up_tone():
    amit = _v("k1", "Amit - Children Cartoon Character", 340)
    amit.age, amit.caps = "young", {**amit.caps, "style": "cute characters_animation", "use_case": "characters_animation"}
    omar = _v("k2", "Omar J - Energetic,Engaging and Animated", 320)
    omar.age, omar.caps = "young", {**omar.caps, "style": "cute characters_animation", "use_case": "characters_animation"}
    kid = dict(gender="male", age="child", tone="playful, cheeky", lang="hi", taken=set())
    a, o = vm.score(amit, **kid), vm.score(omar, **kid)
    assert "made as a child's voice" in a[1] and "made as a child's voice" not in o[1] and a[0] > o[0]
    toon = _v("c1", "Chintu - Versatile Cartoon Character", 161)
    toon.age, toon.caps = "young", {**toon.caps, "style": "modulated characters_animation animated cartoon", "use_case": "characters_animation"}
    pts, why = vm.score(toon, gender="male", age="adult", tone="strict, animated, cartoon", lang="hi", taken=set())
    assert not any(w.startswith("tone fits") for w in why)
    assert any(w.startswith("sounds younger than the character") for w in why)
