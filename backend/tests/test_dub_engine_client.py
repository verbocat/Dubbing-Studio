"""Studio side of Centroid's dubbing engine (app/services/dub_engine.py, connectors/real/centroid_dub.py).

The engine is faked (its _post is replaced), so nothing is called or paid for. Checks: OFF by default, the whole
script goes in one request with speakers, pauses and context lines, engine lines are used, and anything the engine
cannot do (switched off, busy, failing, single failed lines) goes the normal translation route.
"""
from app.connectors.base import PermanentError
from app.connectors.real.centroid_dub import CentroidDubEngine
from app.db.base import session_scope
from app.models import Project, Segment, Speaker
from app.services import dub_engine
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline


def _configure(monkeypatch):
    monkeypatch.setenv("CENTROID_DUB_URL", "http://centroid.test")
    monkeypatch.setenv("CENTROID_DUB_KEY", "studio-key-0123456789abcdef")


def test_off_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("DUB_ENGINE", raising=False)
    calls = []
    monkeypatch.setattr(CentroidDubEngine, "_post", lambda self, body: calls.append(body) or {"lines": []})
    _configure(monkeypatch)
    pid = make_project(tmp_path, "ai_only")
    status, _ = run_pipeline(pid)
    assert status == "done" and calls == []
    with session_scope() as s:
        assert not dub_engine.wanted(s.get(Project, pid))
        assert all(x.translation and "adapt" not in (x.fit or {}) for x in s.query(Segment).filter_by(project_id=pid))


def test_switch_project_and_env(monkeypatch):
    p = Project(name="x", owner_id="u", settings={})
    monkeypatch.delenv("DUB_ENGINE", raising=False)
    assert not dub_engine.wanted(p)
    monkeypatch.setenv("DUB_ENGINE", "centroid_dub")
    assert dub_engine.wanted(p)
    p.settings = {"dub_engine": "off"}                     # a project can opt out
    assert not dub_engine.wanted(p)
    monkeypatch.delenv("DUB_ENGINE")
    p.settings = {"dub_engine": "centroid_dub"}            # one test project first
    assert dub_engine.wanted(p)


def test_engine_lines_used_and_the_rest_goes_the_normal_way(monkeypatch, tmp_path):
    _configure(monkeypatch)
    seen = []

    def fake_post(self, body):
        seen.append(body)
        first = [l for l in body["lines"] if l["translate"]][0]
        return {"engine_version": "dub-adapt-1.0", "usage": {"cost_usd_estimate": 0.001},
                "lines": [{"id": first["id"], "status": "ok", "text": "जैसा देश वैसा भेष।", "register": "casual",
                           "alternates": [{"text": "रोम में रोमन जैसे बनो।"}], "notes": ["idiom adapted"],
                           "fit": {"syllables": 6, "target_syllables": 7}, "confidence": 0.9}]
                + [{"id": l["id"], "status": "failed", "text": "", "reason": "x"} for l in body["lines"][1:]]}
    monkeypatch.setattr(CentroidDubEngine, "_post", fake_post)
    pid = make_project(tmp_path, "ai_only", settings={"dub_engine": "centroid_dub",
                                                       "relationships": [{"speaker": "a", "addressee": "b", "register": "formal"}]})
    status, _ = run_pipeline(pid)
    assert status == "done" and len(seen) == 1                     # the whole script in ONE request
    b = seen[0]
    assert b["client"] == "dubbing-studio" and b["source_lang"] == "en" and b["target_lang"] == "hi"
    assert b["relationships"][0]["register"] == "formal" and b["speakers"]
    with session_scope() as s:
        segs = s.query(Segment).filter_by(project_id=pid).order_by(Segment.start_ms).all()
        assert len(b["lines"]) == len([x for x in segs if x.text.strip()])
        by = {x.id: x for x in segs}
        first = by[b["lines"][0]["id"]]
        assert first.translation == "जैसा देश वैसा भेष।" and first.fit["adapt"]["register"] == "casual"
        assert all(x.translation for x in segs)                      # failed lines got the normal route


def test_engine_down_means_normal_route(monkeypatch, tmp_path):
    _configure(monkeypatch)

    def down(self, body):
        raise PermanentError("Centroid dubbing engine answered 503: busy")
    monkeypatch.setattr(CentroidDubEngine, "_post", down)
    pid = make_project(tmp_path, "ai_only", settings={"dub_engine": "centroid_dub"})
    status, _ = run_pipeline(pid)
    assert status == "done"
    with session_scope() as s:
        assert all(x.translation and "adapt" not in (x.fit or {}) for x in s.query(Segment).filter_by(project_id=pid))


def test_not_configured_means_normal_route(monkeypatch, tmp_path):
    monkeypatch.delenv("CENTROID_DUB_URL", raising=False)
    monkeypatch.delenv("CENTROID_DUB_KEY", raising=False)
    monkeypatch.delenv("CENTROID_API_URL", raising=False)
    pid = make_project(tmp_path, "ai_only", settings={"dub_engine": "centroid_dub"})
    status, _ = run_pipeline(pid)
    assert status == "done"


def test_build_request_pauses_speakers_and_context():
    p = Project(id="p1", name="Show", owner_id="u", source_lang="en", dub_lang="hi",
                settings={"content_profile": {"content_type": "drama", "tone": "tense"}, "allow_fillers": False},
                glossary=[{"source": "Noun", "target": "नाउन"}, {"src": "Centroid"}])
    sp = Speaker(id="s1", label="speaker_0", name="Mehta", gender="male", age="55", notes="stern",
                 settings={"profile": {"role": "boss", "voice_style": "clipped"}})
    a = Segment(id="a", start_ms=1000, end_ms=4000, text="Sit down. Now.", speaker_id="s1",
                words=[{"text": "Sit", "start_ms": 1000, "end_ms": 1300}, {"text": "down.", "start_ms": 1300, "end_ms": 1700},
                       {"text": "Now.", "start_ms": 2500, "end_ms": 2900}], delivery={"emotion": "angry"})
    b = Segment(id="b", start_ms=5000, end_ms=6000, text="Yes sir.", translation="जी सर।", speaker_id="s1")
    body = dub_engine.build_request(p, [a, b], [a], {"s1": sp})
    la, lb = body["lines"]
    assert la["translate"] and la["emotion"] == "angry" and la["pauses"] == [{"at": 0.7, "dur": 0.8}]
    assert not lb["translate"] and lb["current_translation"] == "जी सर।"
    assert body["speakers"][0] == {"id": "s1", "name": "Mehta", "gender": "male", "age": "55", "role": "boss",
                                   "personality": "stern", "speech_style": "clipped"}
    assert body["production"]["content_type"] == "drama" and body["options"]["allow_fillers"] is False
    assert {"source": "Noun", "target": "नाउन", "do_not_translate": False} in body["glossary"]
