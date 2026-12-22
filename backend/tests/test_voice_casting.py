"""Voice library (real names, paging, no duplicates, filters sent to the service) and profile-driven casting.
Only fake connectors and a mocked HTTP layer: no paid call is made."""
import httpx

from app.connectors.base import SpeakerProfile, VoiceInfo
from app.connectors.real import elevenlabs as el
from app.db.base import session_scope
from app.models import Project, Speaker, Voice
from app.services import voices as vsvc
from tests.helpers import make_project, make_user
from tests.test_api import login
from tests.test_pipeline import run_pipeline
from tests.test_voices_api import client


def _mock(monkeypatch, handler):
    calls: list[httpx.Request] = []

    def h(req):
        calls.append(req)
        return handler(req)

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test")
    monkeypatch.setattr(el, "_client", lambda timeout: httpx.Client(base_url=el.BASE, transport=httpx.MockTransport(h)))
    return calls


def test_library_voice_info_has_its_real_name_and_each_language_once():
    vp = el.ElevenLabsVoices()
    v = {"voice_id": "4iqKdEXM12", "name": "nd_4iqKdEXM", "labels": {"gender": "male", "age": "young"},
         "sharing": {"name": "Bittu - Hindi Kid"}, "verified_languages": [{"language": "hi", "model_id": m} for m in ("a", "b", "c")] +
         [{"language": "ar", "model_id": "a"}], "language": "hi"}
    vi = vp._info(v)
    assert vi.name == "Bittu - Hindi Kid" and vi.languages == ["hi", "ar"] and vi.primary_language == "hi"


def test_account_is_read_page_by_page_and_library_search_sends_the_filters(monkeypatch):
    def handler(req: httpx.Request):
        if req.url.path == "/v2/voices":
            tok = req.url.params.get("next_page_token")
            if not tok:
                return httpx.Response(200, json={"voices": [{"voice_id": "a", "name": "A"}], "has_more": True, "next_page_token": "t2"})
            return httpx.Response(200, json={"voices": [{"voice_id": "b", "name": "B"}], "has_more": False, "next_page_token": None})
        assert req.url.path == "/v1/shared-voices"
        return httpx.Response(200, json={"has_more": True, "voices": [
            {"public_owner_id": "own", "voice_id": "bit", "name": "Bittu", "gender": "male", "age": "young", "language": "hi", "is_added_by_user": True},
            {"public_owner_id": "own", "voice_id": "ram", "name": "Ram", "gender": "male", "age": "young", "language": "hi"}]})

    calls = _mock(monkeypatch, handler)
    vp = el.ElevenLabsVoices()
    assert [v.name for v in vp.list_voices()] == ["A", "B"]
    got, more = vp.search_library("hi", {"gender": "male", "age": "child", "q": "bittu"}, page=2)
    q = calls[-1].url.params
    assert (q["language"], q["gender"], q["age"], q["search"], q["page"]) == ("hi", "male", "young", "bittu", "2")
    assert more and got[0].account_voice_id == "bit" and got[1].provider_voice_id == "own/ram" and got[1].needs_add_to_account


def test_explore_shows_library_voices_once_with_real_names_and_pages(monkeypatch):
    lib = [VoiceInfo(provider="fake", provider_voice_id="own/bit", name="Bittu", languages=["hi"], primary_language="hi", gender="male",
                     needs_add_to_account=True, account_voice_id="bit"),
           VoiceInfo(provider="fake", provider_voice_id="own/ram", name="Ram", languages=["hi"], gender="male", needs_add_to_account=True),
           VoiceInfo(provider="fake", provider_voice_id="own/ram", name="Ram", languages=["hi"], gender="male", needs_add_to_account=True)]
    seen: list = []

    def search(self, language="", filters=None, page=0):
        seen.append((language, dict(filters or {}), page))
        return lib, page == 0

    from app.connectors.fakes import FakeVoices

    monkeypatch.setattr(FakeVoices, "search_library", search)
    with session_scope() as s:  # an older build added Bittu to the account under a placeholder name
        s.add(Voice(provider="fake", provider_voice_id="bit", name="nd_bitXXXX1", source="library", in_account=True, languages=["hi"]))
    make_user("coord@example.com", "coordinator")
    with client() as c:
        login(c, "coord@example.com")
        r = c.post("/api/dub/v2/voices/explore", json={"language": "hi", "gender": "male", "age": "young", "q": "bit", "page": 0}).json()
        names = [v["name"] for v in r["items"]]
        assert names == ["Bittu", "Ram"] and r["has_more"] is True  # one entry each, real name, no account voices mixed in
        assert r["items"][0]["in_account"] is True and r["items"][1]["in_account"] is False
        assert seen[0][0] == "hi" and seen[0][1]["gender"] == "male" and seen[0][1]["age"] == "young" and seen[0][1]["q"] == "bit"
        assert c.post("/api/dub/v2/voices/explore", json={"language": "hi", "page": 1}).json()["has_more"] is False
    with session_scope() as s:
        assert s.query(Voice).filter_by(provider_voice_id="bit").one().name == "Bittu"


def test_placeholder_name_never_replaces_a_real_one():
    with session_scope() as s:
        v = vsvc.upsert(s, VoiceInfo(provider="fake", provider_voice_id="x1", name="Bittu"))
        vsvc.upsert(s, VoiceInfo(provider="fake", provider_voice_id="x1", name="nd_x1abcdef"))
        assert v.name == "Bittu"


def _voice(s, pvid, name, **kw):
    v = Voice(provider="fake", provider_voice_id=pvid, name=name, source="library", in_account=kw.pop("in_account", True),
              languages=kw.pop("languages", ["hi"]), gender=kw.pop("gender", "male"), age=kw.pop("age", "young"), accent="", **kw)
    s.add(v)
    s.flush()
    return v


def test_a_voice_made_for_the_language_is_native_even_when_it_lists_many_languages():
    from app.services import voice_match as vmatch

    with session_scope() as s:
        made_for_hi = _voice(s, "n1", "Made for Hindi", languages=["hi", "ar", "uk", "es"], caps={"primary_language": "hi"})
        english = _voice(s, "e1", "English", languages=["en", "hi", "ar", "uk"], caps={"primary_language": "en"})
        pn, why = vmatch.score(made_for_hi, gender="male", age="young", tone="", lang="hi", taken=set())
        pe, _ = vmatch.score(english, gender="male", age="young", tone="", lang="hi", taken=set())
        assert pn > pe and "native hi voice" in why


def test_profile_and_ai_choice_decide_the_voice_but_never_a_wrong_gender(tmp_path, monkeypatch):
    from app.connectors.fakes import FakeLLM
    from app.services import voice_match as vmatch

    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    asked: list = []

    def rank(self, speaker, candidates, language):
        asked.append((speaker, candidates, language))
        return [{"id": "1", "reason": "sounds like a strict teacher"}]

    monkeypatch.setattr(FakeLLM, "rank_voices", rank)
    with session_scope() as s:
        for v in s.query(Voice):
            v.in_account = False  # only the voices below compete
        p = s.get(Project, pid)
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.voice_locked, sp.gender, sp.age, sp.notes = False, "male", "adult", "strict"
        sp.settings = {**(sp.settings or {}), "profile": {"profession": "school teacher", "voice_style": "clear, firm",
                                                          "casting_brief": "a strict middle-aged Hindi teacher"}}
        _voice(s, "t1", "A Teacher", age="adult", caps={"primary_language": "hi", "style": "educator clear calm"})
        _voice(s, "t2", "B Teacher", age="adult", caps={"primary_language": "hi", "style": "professional"})
        _voice(s, "f1", "Woman", gender="female", age="adult", caps={"primary_language": "hi", "style": "educator clear calm"})
        others = s.query(Speaker).filter(Speaker.project_id == pid, Speaker.id != sp.id).all()
        for o in others:
            o.voice_locked = True
        res = vmatch.auto_assign(s, p, [sp])
        assert asked and asked[0][2] == "hi" and asked[0][0]["profession"] == "school teacher"
        assert all(c["gender"] != "female" for c in asked[0][1])  # a wrong gender is never offered
        assert asked[0][1][0]["name"] == "A Teacher"  # the profile words put the educator voice first
        assert res[0]["voice"]["name"] == "B Teacher" and any("AI helper" in r for r in res[0]["reasons"])


def test_casting_still_works_when_the_ai_helper_fails(tmp_path, monkeypatch):
    from app.connectors.base import TransientError
    from app.connectors.fakes import FakeLLM
    from app.services import voice_match as vmatch

    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    monkeypatch.setattr(FakeLLM, "rank_voices", lambda *a: (_ for _ in ()).throw(TransientError("down")))
    with session_scope() as s:
        p = s.get(Project, pid)
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.voice_locked = False
        res = vmatch.auto_assign(s, p, [sp])
        assert res[0]["voice"] and not any("AI helper" in r for r in res[0]["reasons"])


def test_profile_keeps_profession_voice_and_casting_brief():
    from app.pipeline.steps_media import store_profile

    sp = Speaker(project_id="p", label="speaker_0", name="S")
    store_profile(sp, SpeakerProfile(gender="male", age="child", tone=["playful", "cheeky"], profession="student", voice_style="high, bright",
                                     casting_brief="a cheeky 9 year old boy", confidence=0.9, source="ai"))
    prof = sp.settings["profile"]
    assert sp.notes == "playful, cheeky" and prof["profession"] == "student" and prof["casting_brief"] == "a cheeky 9 year old boy"


def test_child_speaker_gets_extra_library_searches():
    from app.services import voice_match as vmatch

    s = Speaker(project_id="p", label="x", name="x", gender="male", age="child")
    got = vmatch._searches(s)
    assert {"gender": "male", "age": "young"} in got and any(x.get("q") == "child" for x in got) and {"gender": "male"} in got


# ---- the whole production decides the feel of every voice (a strict teacher in a children's cartoon is a comic character voice)
KIDS_CARTOON = {"content_type": "animation", "animated": True, "audience": "children", "genre": "comedy",
                "voice_direction": "bright, comic character voices", "preferred_use_cases": ["characters_animation"], "avoid": ["deep narrator"]}


def _lib(s, pvid, name, use_case, descriptive, about, **kw):
    return _voice(s, pvid, name, age=kw.pop("age", "middle_aged"), caps={"primary_language": "hi", "use_case": use_case, "descriptive": descriptive,
                                                                       "style": f"{descriptive} {use_case} {about}"}, **kw)


def test_content_kind_reads_type_and_audience():
    from app.services.voice_match import content_kind

    assert content_kind(KIDS_CARTOON) == "kids_animation"
    assert content_kind({"content_type": "animation", "audience": "family"}) == "kids_animation"
    assert content_kind({"content_type": "animation", "audience": "adults"}) == "animation"
    assert content_kind({"content_type": "documentary", "audience": "adults"}) == "documentary"
    assert content_kind({"content_type": "educational explainer"}) == "e_learning"
    assert content_kind({}) == "" and content_kind({"content_type": "other"}) == ""


def test_in_a_kids_cartoon_the_teacher_gets_a_character_voice_not_a_deep_narrator():
    from app.services import voice_match as vmatch

    with session_scope() as s:
        narrator = _lib(s, "n1", "Deep Narrator", "narrative_story", "deep", "a deep, commanding storyteller with authority")
        comic = _lib(s, "c1", "Comic Uncle", "characters_animation", "modulated", "expressive, funny cartoon character voice")
        kid = _lib(s, "k1", "Cartoon Kid", "characters_animation", "cute", "a kid cartoon character", age="young")
        teacher = Speaker(project_id="p", label="a", name="Teacher", gender="male", age="adult", notes="strict, frustrated",
                          settings={"profile": {"profession": "school teacher", "voice_style": "deep, loud, booming"}})
        cands = [narrator, comic, kid]
        plain = vmatch.ranked(cands, teacher, "hi", set(), {})
        kids = vmatch.ranked(cands, teacher, "hi", set(), KIDS_CARTOON)
        assert plain[0][0].name == "Deep Narrator"  # without knowing the production, the old choice
        assert kids[0][0].name == "Comic Uncle"  # knowing it is a children's cartoon
        assert kids[-1][0].name == "Cartoon Kid" or kids.index(next(t for t in kids if t[0].name == "Cartoon Kid")) > 0
        why = next(t[2] for t in kids if t[0].name == "Deep Narrator")
        assert any("wrong feel" in w or "avoid" in w for w in why)
        doc = vmatch.ranked(cands, teacher, "hi", set(), {"content_type": "documentary", "audience": "adults"})
        assert doc[0][0].name == "Deep Narrator"  # a documentary still wants the narrator


def test_the_ai_helper_sees_the_production_and_character_style_voices(tmp_path, monkeypatch):
    from app.connectors.fakes import FakeLLM
    from app.services import voice_match as vmatch

    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    asked: list = []
    monkeypatch.setattr(FakeLLM, "rank_voices", lambda self, spk, cands, lang: (asked.append((spk, cands)), [])[1])
    with session_scope() as s:
        for v in s.query(Voice):
            v.in_account = False
        p = s.get(Project, pid)
        p.settings = {**(p.settings or {}), "content_profile": KIDS_CARTOON}
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.voice_locked, sp.gender, sp.age = False, "male", "adult"
        for o in s.query(Speaker).filter(Speaker.project_id == pid, Speaker.id != sp.id):
            o.voice_locked = True
        for i in range(14):
            _lib(s, f"nar{i}", f"Narrator {i:02d}", "narrative_story", "calm", "warm male storyteller")
        _lib(s, "cart", "Zed Cartoon", "characters_animation", "deep", "gruff cartoon villain")
        res = vmatch.auto_assign(s, p, [sp])
        spk, cands = asked[0]
        assert spk["production"]["audience"] == "children" and spk["production"]["animated"] is True
        assert any(c["made_for_use"] == "characters_animation" for c in cands)  # always offered, even if not in the top 12
        assert res[0]["voice"]


def test_content_profile_is_saved_and_given_to_each_speaker_profile(tmp_path, monkeypatch):
    from app.connectors.base import ContentProfile
    from app.connectors.fakes import FakeLLM

    got: list = []
    monkeypatch.setattr(FakeLLM, "content_profile", lambda self, script, clips=None: ContentProfile(**KIDS_CARTOON, source="ai"))
    orig = FakeLLM.speaker_profile

    def spy(self, audio_path, sample_text, context="", clips=None, production=None):
        got.append(production)
        return orig(self, audio_path, sample_text, context, clips, production)

    monkeypatch.setattr(FakeLLM, "speaker_profile", spy)
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        cp = s.get(Project, pid).settings["content_profile"]
        assert cp["audience"] == "children" and cp["preferred_use_cases"] == ["characters_animation"]
    assert got and all(g and g["audience"] == "children" for g in got)


def test_gemini_content_profile_answer_is_cleaned():
    from app.connectors.base import ContentProfile

    cp = ContentProfile(content_type="Live Action Drama", audience="Adults", preferred_use_cases="conversational, nonsense", avoid=["", "Booming"],
                        animated="no", confidence="0.7")
    assert (cp.content_type, cp.audience, cp.preferred_use_cases, cp.avoid, cp.animated, cp.confidence) == (
        "live_action_drama", "adults", ["conversational"], ["booming"], False, 0.7)


def test_gemini_content_and_speaker_prompts_carry_the_production(monkeypatch):
    from app.connectors.real.google import Gemini

    g = Gemini()
    seen: list = []
    monkeypatch.setattr(g, "_json", lambda prompt, *a, **k: (seen.append(prompt), [{**KIDS_CARTOON, "audience": "Children"}])[1])
    cp = g.content_profile("speaker_0: Supandi, homework!")
    assert cp.audience == "children" and cp.animated and "Supandi" in seen[0]
    g.speaker_profile(None, "Supandi!", "speaker_0: Supandi!", None, {"audience": "children", "animated": True})
    assert "production as a whole" in seen[1] and "children" in seen[1]
