"""Step 5 (speakers) does its outside calls at the same time, with exactly the same inputs and results as one after another.
Only fake connectors: no paid call is made."""
import hashlib
import threading
import time
from pathlib import Path

import soundfile as sf

from app.connectors.base import PermanentError, SpeakerProfile, VoiceInfo, run_parallel
from app.connectors.fakes import FakeLLM, FakeVoices
from app.db.base import session_scope
from app.models import ConnectorCall, Project, Speaker, Voice
from app.pipeline import steps_media
from app.services import voice_match as vmatch
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline
from tests.test_voice_casting import KIDS_CARTOON, _lib


def _spy_profiles(monkeypatch, delay=0.0):
    """Record what each speaker profile call is given (the audio by its bytes) and from which thread."""
    seen: list[dict] = []
    lock = threading.Lock()
    orig = FakeLLM.speaker_profile

    def spy(self, audio_path, sample_text, context="", clips=None, production=None):
        audio = hashlib.sha256(Path(audio_path).read_bytes()).hexdigest() if audio_path else None
        clip_bytes = sorted(hashlib.sha256(Path(c).read_bytes()).hexdigest() for c in clips or [])
        time.sleep(delay)
        with lock:
            seen.append({"sample": sample_text, "context": context, "production": production, "audio": audio, "clips": len(clip_bytes),
                         "thread": threading.current_thread().name})
        return orig(self, audio_path, sample_text, context, clips, production)

    monkeypatch.setattr(FakeLLM, "speaker_profile", spy)
    return seen


def test_speakers_judged_together_get_the_same_inputs_and_answers_as_one_by_one(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    seen = _spy_profiles(monkeypatch, delay=1.0)
    with session_scope() as s:
        p = s.get(Project, pid)
        p.settings = {**(p.settings or {}), "content_profile": KIDS_CARTOON}
        tr = steps_media._load_transcript(s, pid)
        labels = sorted({w.speaker for w in tr.words})
        assert len(labels) >= 2
        alone = {lab: steps_media.describe_speaker(p, tr, lab) for lab in labels}
        one_by_one = sorted((x for x in seen), key=lambda x: x["sample"])
        seen.clear()
        t0 = time.time()
        together = steps_media.describe_speakers(p, tr, labels)
        took = time.time() - t0
    key = lambda x: {k: v for k, v in x.items() if k != "thread"}  # noqa: E731
    assert [key(x) for x in sorted(seen, key=lambda x: x["sample"])] == [key(x) for x in one_by_one]  # same inputs, byte for byte
    assert all(x["production"]["audience"] == "children" for x in seen)
    assert {lab: prof.model_dump() for lab, prof in together.items()} == {lab: prof.model_dump() for lab, prof in alone.items()}
    assert len({x["thread"] for x in seen}) == len(labels)  # really at the same time
    assert took < 1.0 * len(labels)  # one after another it takes at least 1 s per speaker


def test_voice_sample_is_16khz_mono_and_keeps_the_same_speech(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        p = s.get(Project, pid)
        tr = steps_media._load_transcript(s, pid)
        lab = sorted({w.speaker for w in tr.words})[0]
        path = steps_media._voice_sample(p, tr.words, lab)
        assert path and steps_media._voice_sample(pid, tr.words, lab) == path  # the id alone works too (used by the workers)
    info = sf.info(path)
    assert info.samplerate == 16000 and info.channels == 1
    talk = sum(min(b, a + 8000) - a for a, b in steps_media._runs(tr.words, lab)[:50]) / 1000
    assert info.duration > 0.5 and info.duration <= max(talk, 0) + 0.5
    Path(path).unlink(missing_ok=True)


def test_a_failing_profile_falls_back_to_pitch_for_that_speaker_only(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        tr = steps_media._load_transcript(s, pid)
        labels = sorted({w.speaker for w in tr.words})
    bad = labels[0]
    orig = FakeLLM.speaker_profile

    def flaky(self, audio_path, sample_text, context="", clips=None, production=None):
        if f"{bad} (the speaker to describe)" in context:
            raise PermanentError("credits are depleted")
        return orig(self, audio_path, sample_text, context, clips, production)

    monkeypatch.setattr(FakeLLM, "speaker_profile", flaky)
    monkeypatch.setattr(steps_media, "median_pitch", lambda path: 330.0)
    with session_scope() as s:
        p = s.get(Project, pid)
        out = steps_media.describe_speakers(p, tr, labels)
        assert out[bad].source == "pitch" and out[bad].age == "child"
        assert all(out[lab].source != "pitch" for lab in labels[1:])
        calls = s.query(ConnectorCall).filter_by(project_id=pid, operation="speaker_profile").all()
        assert sorted(c.status for c in calls[-len(labels):]) == sorted(["error"] + ["ok"] * (len(labels) - 1))  # every call is logged


def test_run_parallel_keeps_order_errors_and_logs_every_call():
    from app.connectors.base import log_call

    def work(i):
        time.sleep(0.2)
        log_call("llm:fake", f"op{i}", "ok", units=1, cost=0.001, project_id="pp")
        if i == 2:
            raise ValueError("boom")
        return i * 10

    t0 = time.time()
    res = run_parallel(work, [0, 1, 2, 3])
    assert time.time() - t0 < 0.6
    assert [r for r, _ in res] == [0, 10, None, 30] and isinstance(res[2][1], ValueError)
    with session_scope() as s:
        ops = [c.operation for c in s.query(ConnectorCall).filter_by(project_id="pp").order_by(ConnectorCall.id)]
    assert sorted(ops) == ["op0", "op1", "op2", "op3"]
    assert run_parallel(work, [1]) == [(10, None)]  # one item: simply runs here
    assert run_parallel(work, []) == []


def _paged_library(monkeypatch, fail_on: dict | None = None):
    """A fake library: every search has two pages of 3 voices; the search matching fail_on is refused."""
    asked: list = []
    lock = threading.Lock()

    def search(self, language="", filters=None, page=0):
        f = {k: v for k, v in (filters or {}).items() if k != "page_size"}
        with lock:
            asked.append((tuple(sorted(f.items())), page))
        time.sleep(0.1)
        if fail_on is not None and f == fail_on:
            raise PermanentError("library not on this plan")
        tag = "-".join(f"{k}{v}" for k, v in sorted(f.items())) or "all"
        rows = [VoiceInfo(provider="fake", provider_voice_id=f"own/{tag}-{page}-{i}", name=f"{tag} {page} {i}", languages=["hi"],
                          gender=f.get("gender", "male"), age="young", needs_add_to_account=True) for i in range(3)]
        return rows, page == 0

    monkeypatch.setattr(FakeVoices, "search_library", search)
    return asked


def _serial_reference(p, speakers, fail_on=None):
    """What the old one-at-a-time loop stored: every page of every search in order, stopping at the first failure."""
    seen, names = set(), []
    for s in speakers:
        for flt in vmatch._searches(s, vmatch.project_content(p)):
            key = tuple(sorted(flt.items()))
            if key in seen:
                continue
            seen.add(key)
            if fail_on is not None and flt == fail_on:
                return names
            tag = "-".join(f"{k}{v}" for k, v in sorted(flt.items())) or "all"
            names += [f"{tag} {page} {i}" for page in range(vmatch.LIBRARY_PAGES) for i in range(3)]
    return names


def test_library_searches_run_together_and_store_the_same_voices(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    asked = _paged_library(monkeypatch)
    with session_scope() as s:
        p = s.get(Project, pid)
        p.settings = {**(p.settings or {}), "content_profile": KIDS_CARTOON}
        spk = s.query(Speaker).filter_by(project_id=pid).all()
        spk[0].gender, spk[0].age = "male", "child"
        for o in spk[1:]:
            o.gender, o.age = "male", "adult"
        before = {v.name for v in s.query(Voice)}
        t0 = time.time()
        found = vmatch.search_library(s, p, spk)
        took = time.time() - t0
        want = _serial_reference(p, spk)
        stored = sorted(v.name for v in s.query(Voice) if v.name not in before)
    assert found == len(want) and stored == sorted(want)
    assert len(asked) == len(want) // 3  # one call per page, nothing asked twice
    assert took < 0.1 * len(asked) / 2  # not one after another


def test_a_refused_library_search_stops_where_the_plain_loop_stopped(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        p = s.get(Project, pid)
        p.settings = {**(p.settings or {}), "content_profile": KIDS_CARTOON}
        sp = s.query(Speaker).filter_by(project_id=pid).first()
        sp.gender, sp.age = "male", "child"
        flts = vmatch._searches(sp, KIDS_CARTOON)
        bad = flts[2]
        _paged_library(monkeypatch, fail_on=bad)
        before = {v.name for v in s.query(Voice)}
        found = vmatch.search_library(s, p, [sp])
        want = _serial_reference(p, [sp], fail_on=bad)
        stored = sorted(v.name for v in s.query(Voice) if v.name not in before)
    assert want and found == len(want) and stored == sorted(want)


def _cast_two(s, pid):
    p = s.get(Project, pid)
    p.settings = {**(p.settings or {}), "content_profile": KIDS_CARTOON}
    for v in s.query(Voice):
        v.in_account = False
    spk = s.query(Speaker).filter_by(project_id=pid).order_by(Speaker.label).all()[:2]
    for o in s.query(Speaker).filter(Speaker.project_id == pid, Speaker.id.notin_([x.id for x in spk])):
        o.voice_locked = True
    spk[0].voice_locked, spk[0].gender, spk[0].age = False, "male", "young"
    spk[1].voice_locked, spk[1].gender, spk[1].age = False, "male", "adult"
    _lib(s, "own/c1", "Comic One", "characters_animation", "modulated", "funny cartoon character", in_account=False)
    _lib(s, "own/c2", "Comic Two", "characters_animation", "modulated", "funny cartoon character", in_account=False)
    _lib(s, "own/c3", "Comic Three", "characters_animation", "upbeat", "cartoon character", in_account=False)
    return p, spk


def test_chosen_library_voices_are_added_together_and_never_shared(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    monkeypatch.setattr(FakeLLM, "rank_voices", lambda *a: [])
    added, threads = [], set()

    def add(self, provider_voice_id, name=""):
        time.sleep(0.3)
        added.append(provider_voice_id)
        threads.add(threading.current_thread().name)
        return "acct_" + provider_voice_id.split("/")[-1]

    monkeypatch.setattr(FakeVoices, "add_to_account", add)
    with session_scope() as s:
        p, spk = _cast_two(s, pid)
        t0 = time.time()
        res = vmatch.auto_assign(s, p, spk, include_library=True)
        took = time.time() - t0
        ids = [r["voice"]["id"] for r in res]
        assert len(set(ids)) == 2 and all(s.get(Voice, i).in_account for i in ids)
        assert all("added to your voice account" in r["reasons"] for r in res)
        assert {s.get(Voice, i).provider_voice_id for i in ids} == {"acct_" + a.split("/")[-1] for a in added}
        assert all(s.get(Speaker, x.id).voice_id in ids for x in spk)
    assert len(added) == 2 and len(threads) == 2 and took < 0.55


def test_a_refused_voice_is_replaced_by_the_next_best_for_that_speaker_only(tmp_path, monkeypatch):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    monkeypatch.setattr(FakeLLM, "rank_voices", lambda *a: [])
    tried: list = []

    def add(self, provider_voice_id, name=""):
        tried.append(name)
        if len([t for t in tried if t == name]) == 1 and name == first_pick[0]:
            raise PermanentError("voice slot limit reached")
        return "acct_" + provider_voice_id.split("/")[-1]

    monkeypatch.setattr(FakeVoices, "add_to_account", add)
    with session_scope() as s:
        p, spk = _cast_two(s, pid)
        dry = vmatch.auto_assign(s, p, spk, include_library=True, dry_run=True)
        first_pick = [dry[0]["voice"]["name"]]
        res = vmatch.auto_assign(s, p, spk, include_library=True)
        names = [r["voice"]["name"] for r in res]
        assert first_pick[0] not in names and len(set(names)) == 2
        assert all(s.get(Voice, r["voice"]["id"]).in_account for r in res)
        refused = s.query(Voice).filter_by(name=first_pick[0]).one()
        assert not refused.in_account


def test_a_wish_for_a_deep_voice_earns_nothing_in_a_kids_cartoon_but_a_narrator_keeps_his_voice():
    with session_scope() as s:
        deep = _lib(s, "d1", "Deep Comic", "characters_animation", "deep", "deep, confident cartoon voice")
        bright = _lib(s, "b1", "Bright Comic", "characters_animation", "modulated", "expressive cartoon voice")
        teacher = Speaker(project_id="p", label="a", name="Teacher", gender="male", age="adult", notes="authoritative, strict",
                          settings={"profile": {"profession": "school teacher", "voice_style": "deep, booming",
                                                "casting_brief": "a deep authoritative teacher"}})
        plain = dict((v.name, (pts, why)) for v, pts, why in vmatch.ranked([deep, bright], teacher, "hi", set(), {}))
        kids = dict((v.name, (pts, why)) for v, pts, why in vmatch.ranked([deep, bright], teacher, "hi", set(), KIDS_CARTOON))
        assert any(w.startswith("tone fits") for w in plain["Deep Comic"][1])  # without the production, as before
        assert not any(w.startswith("tone fits") for w in kids["Deep Comic"][1])  # the cartoon decides how he should sound
        assert kids["Bright Comic"][0] > kids["Deep Comic"][0]
        doc = {"content_type": "documentary", "audience": "adults", "avoid": ["deep narrator"]}
        storyteller = _lib(s, "n1", "Deep Narrator", "narrative_story", "deep", "a deep narrator voice")
        narrator = Speaker(project_id="p", label="b", name="Narrator", gender="male", age="adult", notes="calm",
                           settings={"profile": {"profession": "narrator", "role": "narrator"}})
        host = Speaker(project_id="p", label="c", name="Guest", gender="male", age="adult", notes="calm",
                       settings={"profile": {"profession": "doctor"}})
        _, why_n = vmatch.ranked([storyteller], narrator, "hi", set(), doc)[0][1:]
        _, why_g = vmatch.ranked([storyteller], host, "hi", set(), doc)[0][1:]
        assert not any("avoid" in w for w in why_n) and any("avoid" in w for w in why_g)


def test_without_a_known_production_scores_are_unchanged():
    with session_scope() as s:
        v = _lib(s, "x1", "Deep Comic", "characters_animation", "deep", "deep, confident cartoon voice")
        args = dict(gender="male", age="adult", tone="authoritative deep", lang="hi", taken=set(), profession="teacher", brief="deep voice")
        assert vmatch.score(v, **args) == vmatch.score(v, **args, content={}) == vmatch.score(v, **args, content=None, role="")
        assert vmatch.score(v, **args)[0] > 0


def test_step5_reads_account_voices_and_the_video_at_the_same_time(tmp_path, monkeypatch):
    from app.connectors.base import ContentProfile

    seen = _spy_profiles(monkeypatch)
    order: list = []
    orig_list = FakeVoices.list_voices

    def slow_list(self, language="", filters=None):
        order.append(("list", threading.current_thread().name))
        time.sleep(0.3)
        return orig_list(self, language, filters)

    def content(self, script, clips=None):
        order.append(("content", threading.current_thread().name))
        time.sleep(0.3)
        return ContentProfile(**KIDS_CARTOON, source="ai")

    monkeypatch.setattr(FakeVoices, "list_voices", slow_list)
    monkeypatch.setattr(FakeLLM, "content_profile", content)
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        p = s.get(Project, pid)
        assert p.settings["content_profile"]["audience"] == "children"
        spk = s.query(Speaker).filter_by(project_id=pid).all()
        assert spk and all(x.voice_id and x.gender for x in spk)
        ops = {c.operation for c in s.query(ConnectorCall).filter_by(project_id=pid)}
        assert {"content_profile", "speaker_profile"} <= ops
    assert seen and all(x["production"]["audience"] == "children" for x in seen)
    names = {n for k, n in order if k in ("list", "content")}
    assert len(names) >= 2  # the two ran in different threads


_ = SpeakerProfile
