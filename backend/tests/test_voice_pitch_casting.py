"""Casting checks how a voice really sounds (its pitch, measured from the free preview clip), not only its labels.

Replays Subandi Video 5: the strict adult male teacher got "Adik M - Animated Comedy Character", labelled male/young in the voice
library, whose dubbed lines measured about 308 Hz (a woman's or child's pitch). Fake connectors only: no paid call."""
import httpx
import numpy as np
import soundfile as sf

from app.connectors.fakes import FakeLLM, FakeVoices
from app.connectors.real import elevenlabs as el
from app.db.base import session_scope
from app.models import Project, Speaker, Voice
from app.services import voice_match as vmatch
from app.services import voices as vsvc
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline

KIDS_CARTOON = {"content_type": "animation", "animated": True, "audience": "family", "genre": "comedy",
                "tone": "funny, light, playful", "preferred_use_cases": ["characters_animation", "entertainment_tv"],
                "avoid": ["deep narrator", "monotone", "news anchor"]}


def _tone(path: str, hz: float, secs: float = 2.0) -> None:
    """A voiced, harmonic sound at this pitch (enough for the pitch tracker)."""
    sr = 16000
    t = np.arange(int(sr * secs)) / sr
    x = sum(np.sin(2 * np.pi * hz * k * t) / k for k in range(1, 6)) * 0.2
    sf.write(path, x.astype(np.float32), sr, format="WAV")


def _previews(monkeypatch, pitch_by_url: dict, fail: set | None = None):
    fetched: list[str] = []

    def preview_audio(self, url, out_path):
        fetched.append(url)
        if url in (fail or set()):
            raise el.TransientError("preview down") if hasattr(el, "TransientError") else RuntimeError("preview down")
        if url not in pitch_by_url:
            return False
        _tone(out_path, pitch_by_url[url])
        return True

    monkeypatch.setattr(FakeVoices, "preview_audio", preview_audio)
    return fetched


def _lib(s, pvid, name, gender, age, use_case, descriptive, about, pitch_url):
    v = Voice(provider="fake", provider_voice_id=pvid, name=name, source="library", in_account=True, languages=["hi"],
              gender=gender, age=age, accent="standard", preview_url=pitch_url,
              caps={"primary_language": "hi", "use_case": use_case, "descriptive": descriptive, "style": f"{descriptive} {use_case} {about}"})
    s.add(v)
    s.flush()
    return v


def _setup(tmp_path, s, pid):
    for v in s.query(Voice):
        v.in_account = False  # only the voices made by the test compete
    p = s.get(Project, pid)
    p.settings = {**(p.settings or {}), "content_profile": KIDS_CARTOON}
    sp = s.query(Speaker).filter_by(project_id=pid).first()
    sp.voice_locked, sp.gender, sp.age, sp.notes = False, "male", "adult", "exasperated, strict, booming, demanding"
    sp.settings = {**(sp.settings or {}), "profile": {"profession": "school teacher", "role": "strict teacher and comic foil",
                                                      "voice_style": "animated, exasperated, mid-low pitch, comedic",
                                                      "source_voice": "deep, loud, gruff, expressive"}}
    for o in s.query(Speaker).filter(Speaker.project_id == pid, Speaker.id != sp.id):
        o.voice_locked = True
    return p, sp


SUBANDI_VOICES = [  # (id, name, gender, age, use case, descriptive, about, measured pitch)
    ("adik", "Adik M - Animated Comedy Character", "male", "young", "characters_animation", "hyped",
     "Loud, playful, larger-than-life animated Hindi comedy, cartoon series", 308.0),
    ("vedish", "Vedish - Expressive, Clear and Dramatic", "male", "middle_aged", "characters_animation", "modulated",
     "lively, animated, expressive, clear articulation", 131.0),
    ("rudra", "Rudra - Warm, Calm and Natural", "male", "middle_aged", "narrative_story", "deep", "deep commanding narrator", 113.0),
]


def test_the_teacher_never_gets_a_male_labelled_voice_that_sounds_like_a_woman(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    pitches = {f"https://x/{vid}.mp3": hz for vid, *_, hz in SUBANDI_VOICES}
    fetched = _previews(monkeypatch, pitches)
    asked: list = []

    def rank(self, speaker, candidates, language):  # the AI helper liked Adik M best in the real run
        asked.append(candidates)
        best = next((c for c in candidates if c["name"].startswith("Adik")), candidates[0])
        return [{"id": best["id"], "reason": "loud, hyped comedy energy"}]

    monkeypatch.setattr(FakeLLM, "rank_voices", rank)
    with session_scope() as s:
        p, sp = _setup(tmp_path, s, pid)
        for vid, name, g, a, uc, de, about, _ in SUBANDI_VOICES:
            _lib(s, vid, name, g, a, uc, de, about, f"https://x/{vid}.mp3")
        res = vmatch.auto_assign(s, p, [sp])
        assert res[0]["voice"]["name"].startswith("Vedish"), res[0]
        assert all(not c["name"].startswith("Adik") for c in asked[0])  # never even offered
        assert any(c.get("measured_pitch_hz") == 131 for c in asked[0])  # the AI helper hears the pitch too
        adik = s.query(Voice).filter_by(provider_voice_id="adik").one()
        assert 290 < adik.caps["pitch_hz"] < 330
        _, why = vmatch.score(adik, gender="male", age="adult", tone="", lang="hi", taken=set())
        assert any("too high for a grown man" in w for w in why)
        n = len(fetched)
        vmatch.auto_assign(s, p, [sp])  # measured once per voice, then kept
        assert len(fetched) == n


def test_casting_by_labels_still_works_when_previews_cannot_be_fetched(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    _previews(monkeypatch, {}, fail={f"https://x/{vid}.mp3" for vid, *_ in SUBANDI_VOICES})
    with session_scope() as s:
        p, sp = _setup(tmp_path, s, pid)
        for vid, name, g, a, uc, de, about, _ in SUBANDI_VOICES:
            _lib(s, vid, name, g, a, uc, de, about, f"https://x/{vid}.mp3")
        res = vmatch.auto_assign(s, p, [sp], use_ai=False)
        assert res[0]["voice"]  # nothing measured: the old label-based choice, no crash
        assert all("pitch_hz" not in (v.caps or {}) for v in s.query(Voice).filter(Voice.provider_voice_id.in_(["adik", "vedish"])))


def test_pitch_rules_by_gender_and_age():
    with session_scope() as s:
        high = Voice(provider="fake", provider_voice_id="h", name="High", gender="male", age="young", accent="", caps={"pitch_hz": 300.0})
        mid = Voice(provider="fake", provider_voice_id="m", name="Mid", gender="male", age="young", accent="", caps={"pitch_hz": 165.0})
        low_f = Voice(provider="fake", provider_voice_id="lf", name="Low woman", gender="female", age="middle_aged", accent="", caps={"pitch_hz": 118.0})
        unmeasured = Voice(provider="fake", provider_voice_id="u", name="Unknown", gender="male", age="young", accent="", caps={})
        assert vmatch.pitch_clash(high, "male", "adult") and vmatch.pitch_clash(high, "male", "young")
        assert not vmatch.pitch_clash(mid, "male", "adult")
        assert vmatch.pitch_clash(low_f, "female", "adult")
        assert not vmatch.pitch_clash(high, "male", "child")  # a boy's voice is high: fine
        assert not vmatch.pitch_clash(unmeasured, "male", "adult")  # nothing measured: labels decide, as before
        assert not vmatch.pitch_clash(high, "", "")  # profile truly unknown: no rule
        # a child: the voice that really sounds young wins over one that only says so
        hi_kid, _ = vmatch.score(high, gender="male", age="child", tone="", lang="hi", taken=set())
        lo_kid, _ = vmatch.score(Voice(provider="fake", provider_voice_id="l", name="Low", gender="male", age="young",
                                       accent="", caps={"pitch_hz": 120.0}), gender="male", age="child", tone="", lang="hi", taken=set())
        assert hi_kid > lo_kid
        s.rollback()


def test_measure_pitch_skips_voices_without_a_preview_and_keeps_other_caps(tmp_path, monkeypatch):
    _previews(monkeypatch, {"https://x/a.mp3": 200.0})
    with session_scope() as s:
        a = Voice(provider="fake", provider_voice_id="a", name="A", source="library", preview_url="https://x/a.mp3",
                  caps={"cps_by_lang": {"hi": 10}})
        b = Voice(provider="fake", provider_voice_id="b", name="B", source="library", preview_url="", caps={})
        s.add_all([a, b])
        s.flush()
        assert vsvc.measure_pitch(s, [a, b]) == 1
        assert 190 < a.caps["pitch_hz"] < 210 and a.caps["cps_by_lang"] == {"hi": 10}
        assert "pitch_hz" not in b.caps


def test_elevenlabs_preview_sends_the_key_only_to_elevenlabs(monkeypatch, tmp_path):
    seen: list[httpx.Request] = []
    real_client = httpx.Client

    def client(**kw):
        kw.pop("follow_redirects", None)
        return real_client(transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, content=b"RIFF"))[1]), **kw)

    monkeypatch.setenv("ELEVENLABS_API_KEY", "secret")
    monkeypatch.setattr(el.httpx, "Client", client)
    vp = el.ElevenLabsVoices()
    assert vp.preview_audio("https://storage.googleapis.com/eleven-public-prod/x.mp3", str(tmp_path / "a"))
    assert vp.preview_audio("https://api.us.elevenlabs.io/v1/voices/x/previews/audio?payload=1", str(tmp_path / "b"))
    assert not vp.preview_audio("http://plain/x.mp3", str(tmp_path / "c"))
    assert "xi-api-key" not in seen[0].headers and seen[1].headers["xi-api-key"] == "secret"


DRAMA = {"content_type": "live_action_drama", "animated": False, "audience": "adults", "genre": "crime_drama",
         "tone": "tense, gritty, serious, threatening", "preferred_use_cases": ["narrative_story", "entertainment_tv"],
         "avoid": ["bright", "cheerful", "announcer", "comic", "childish"]}


def test_in_a_crime_drama_the_drug_dealer_gets_an_actor_not_a_horror_story_narrator():
    """Breaking Bad: Speaker 1 (drug dealer, gritty, menacing) got "Bharadwaj - Deep, Expressive & Horror", a horror-story narrator
    that sounded old and read out. In a drama every speaker is acted: a voice made to act a menacing character must win."""
    with session_scope() as s:
        def lib(pvid, name, age, uc, de, about):
            v = Voice(provider="fake", provider_voice_id=pvid, name=name, source="library", in_account=True, languages=["hi"],
                      gender="male", age=age, accent="standard", caps={"primary_language": "hi", "use_case": uc, "descriptive": de,
                                                                       "style": f"{de} {uc} {about}", "pitch_hz": 115.0})
            s.add(v)
            return v

        narrator = lib("bh", "Bharadwaj - Deep, Expressive & Horror", "middle_aged", "narrative_story", "deep",
                       "heavy, gravelly baritone, deliberate articulation, horror and thriller storytelling, crime files")
        wise = lib("gu", "Guru - Wise & Intense Folklore Narrator", "middle_aged", "narrative_story", "intense", "wise folklore narrator")
        actor = lib("rk", "Rakshit - Angry & Intense Movie Actor", "middle_aged", "characters_animation", "intense",
                    "raw, intense movie actor for angry, menacing villain and gangster scenes")
        tv = lib("sh", "Shivraj - Natural, Steady and Expressive", "middle_aged", "conversational", "calm", "natural conversational dialogue")
        s.flush()
        dealer = Speaker(project_id="p", label="a", name="Speaker 1", gender="male", age="adult", notes="aggressive, confident, threatening",
                         settings={"profile": {"profession": "drug dealer", "role": "villain", "voice_style": "gritty, menacing, tough, grounded",
                                               "casting_brief": "a male adult voice actor with a deep, raspy, menacing tone"}})
        order = vmatch.ranked([narrator, wise, actor, tv], dealer, "hi", set(), DRAMA)
        assert order[0][0].name.startswith("Rakshit"), [(t[0].name, t[1]) for t in order]
        why = next(t[2] for t in order if t[0] is narrator)
        assert any("read stories aloud" in w for w in why)
        assert any("older" in w for w in next(t[2] for t in order if t[0] is wise))
        assert order.index(next(t for t in order if t[0] is tv)) < order.index(next(t for t in order if t[0] is narrator))
        # the AI's own wish for narrative_story never makes a storyteller right for a drama
        assert not any(w == "made for narrative story" for w in why)
        # a narrator in a documentary is still the right voice: nothing changes there
        doc = vmatch.ranked([narrator, actor], dealer, "hi", set(), {"content_type": "documentary", "audience": "adults"})
        assert not any("read stories" in w for t in doc for w in t[2])
        # and the library is also searched for the kind of character
        assert any(f.get("q") == "gangster" for f in vmatch._searches(dealer, DRAMA))
        assert not any(f.get("q") for f in vmatch._searches(dealer, {"content_type": "documentary"}))
        s.rollback()


def test_the_cartoon_keeps_the_casting_that_worked_before_the_engine():
    """Subandi 6: the teacher got "Chintu - Versatile Cartoon Character" (young) and the boy "Pintu" at 390 Hz. Before, the
    teacher got Vedish (an expressive grown-up character voice) and the boy Amit (340 Hz), which the user liked."""
    kids = {"content_type": "animation", "animated": True, "audience": "children", "genre": "comedy",
            "preferred_use_cases": ["characters_animation", "entertainment_tv"], "avoid": ["deep narrator", "news anchor", "booming"]}
    with session_scope() as s:
        def lib(pvid, name, age, de, about, hz):
            v = Voice(provider="fake", provider_voice_id=pvid, name=name, source="library", in_account=True, languages=["hi"],
                      gender="male", age=age, accent="standard", caps={"primary_language": "hi", "use_case": "characters_animation",
                                                                       "descriptive": de, "style": f"{de} characters_animation {about}",
                                                                       "pitch_hz": hz})
            s.add(v)
            return v

        vedish = lib("ve", "Vedish - Expressive, Clear and Dramatic", "middle_aged", "modulated",
                     "lively, animated, engaging, perfect for captivating audiobook listeners, fiction and folklore", 131.0)
        chintu = lib("ch", "Chintu - Versatile Cartoon Character", "young", "modulated", "versatile cartoon character voice", 161.6)
        amit = lib("am", "Amit - Children Cartoon Character", "young", "modulated", "playful, animated cartoon characters kids love", 340.4)
        pintu = lib("pi", "Pintu - Playful Comedic Character", "young", "excited", "playful comedic cartoon character", 390.2)
        s.flush()
        teacher = Speaker(project_id="p", label="a", name="Teacher", gender="male", age="adult", notes="strict, frustrated, animated",
                          settings={"profile": {"profession": "school teacher", "voice_style": "stern, comic, animated, booming"}})
        boy = Speaker(project_id="p", label="b", name="Boy", gender="male", age="child", notes="playful, cheeky",
                      settings={"profile": {"profession": "student", "voice_style": "comic, animated, playful, youthful"}})
        assert vmatch.ranked([vedish, chintu], teacher, "hi", set(), kids)[0][0] is vedish
        order = vmatch.ranked([amit, pintu], boy, "hi", set(), kids)
        assert order[0][0] is amit and any("squeaky" in w for w in order[1][2])
        s.rollback()
