import subprocess
import sys
from pathlib import Path

from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]


def test_alembic_migration_matches_models(tmp_path):
    import os

    env = {**os.environ, "DATA_DIR": str(tmp_path), "DATABASE_URL": ""}
    for cmd in (["upgrade", "head"], ["check"]):
        r = subprocess.run([sys.executable, "-m", "alembic", *cmd], cwd=BACKEND, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    assert (tmp_path / "dubbing.db").exists()  # DATABASE_URL derived from DATA_DIR


def test_words_fades_profiles_estimate_and_track_delete(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    seg = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]
    w = client.get(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}/words").json()["items"]
    assert w and w[0]["end"] > w[0]["start"]
    r = client.patch(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}", json={"fade_in_ms": 120, "fade_out_ms": 9999, "revision": seg["revision"]})
    assert r.status_code == 200 and r.json()["fade_in_ms"] == 120 and r.json()["fade_out_ms"] == 5000
    ids = {p["id"] for p in client.get("/api/dub/v2/loudness-profiles").json()["items"]}
    assert {"netflix", "ebu_r128", "web", "custom"} <= ids
    est = client.post("/api/dub/v2/projects/estimate", json={"duration_s": 600, "mode": "ai_only"}).json()
    assert est["total_usd"] == 0 and len(est["lines"]) == 5
    tr = client.get(f"/api/dub/v2/projects/{pid}/tracks").json()["items"]
    assert client.delete(f"/api/dub/v2/projects/{pid}/tracks/{tr[0]['id']}").status_code in (200, 409)


def test_regenerate_rebuilds_the_mix(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import JobStep

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    seg = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]
    jid = client.post(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}/regenerate").json()["job_id"]
    drain()
    with session_scope() as s:
        steps = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=jid)}
    assert steps["voice"] == "done" and steps["fit_audio"] == "done" and steps["mix"] == "done"


def _add_sound(pid, translation, speaker):
    from app.db.base import session_scope
    from app.models import Segment, Speaker

    with session_scope() as s:
        spk = s.query(Speaker).filter_by(project_id=pid).first() if speaker else None
        seg = Segment(project_id=pid, idx=99, start_ms=1000, end_ms=1800, text="[laughs]", translation=translation,
                      speaker_id=spk.id if spk else None, kind="effort_non_speech", status="approved", audio_stale=False,
                      status_reason="non-speech: leave" if not translation else "non-speech: dub")
        s.add(seg)
        s.flush()
        return seg.id


def _audio_of(sid):
    from app.db.base import session_scope
    from app.models import Segment, SegmentAudio

    with session_scope() as s:
        seg = s.get(Segment, sid)
        a = s.get(SegmentAudio, seg.active_audio_id) if seg.active_audio_id else None
        return (a.source, a.provider, a.duration_ms) if a else None


def test_sound_line_leave_keeps_the_original_sound(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "", speaker=False)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    got = _audio_of(sid)
    assert got and got[0] == "original" and got[2] > 500


def test_sound_line_dub_is_spoken_by_the_speakers_voice(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "[laughs]", speaker=True)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    got = _audio_of(sid)
    assert got and got[0] == "tts" and got[1] == "fake"


def test_elevenlabs_sound_line_keeps_its_tag():
    from app.connectors.base import PermanentError, TTSRequest
    from app.connectors.real.elevenlabs import ElevenLabsTTS

    t = ElevenLabsTTS()
    assert t.adapt_text(TTSRequest(text="[laughs]", language="hi", voice_id="v", model="eleven_v3", delivery=None, rate=1.0)) == "[laughs] ha ha ha"
    try:
        t.adapt_text(TTSRequest(text="[laughs]", language="hi", voice_id="v", model="eleven_multilingual_v2", delivery=None, rate=1.0))
        raise AssertionError("expected a clear error")
    except PermanentError as e:
        assert "cannot perform" in str(e)


def test_a_voice_failure_is_cleared_once_the_voice_works(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "[laughs]", speaker=True)
    with session_scope() as s:
        seg = s.get(Segment, sid)
        seg.status, seg.status_reason = "needs_review", "voice generation failed: ElevenLabs rejected the request (400)"
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    with session_scope() as s:
        seg = s.get(Segment, sid)
        assert seg.status == "audio_rendered" and not seg.status_reason


def test_ai_only_edit_needs_no_approval_and_regenerates(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    seg = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]
    r = client.patch(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}", json={"translation": "नमस्ते दोस्तों, स्वागत है", "revision": seg["revision"]})
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text  # not "in review"
    jid = client.post(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}/regenerate").json()["job_id"]
    drain()
    after = client.get(f"/api/dub/v2/projects/{pid}/segments/{seg['id']}").json()
    assert after["status"] == "audio_rendered" and not after["audio_stale"], after
    from app.db.base import session_scope
    from app.models import JobStep

    with session_scope() as s:
        steps = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=jid)}
    assert steps["qc_export"] == "done" and steps["download"] == "done"  # files refreshed without a sign-off


def _speaker_set(pid, specs):
    """Replace the project's speakers with (gender, age, tone) specs, each owning a few lines."""
    from app.db.base import session_scope
    from app.models import Segment, Speaker

    with session_scope() as s:
        old = s.query(Speaker).filter_by(project_id=pid).all()
        segs = s.query(Segment).filter_by(project_id=pid).all()
        out = []
        for i, (g, a, t) in enumerate(specs):
            spk = old[i] if i < len(old) else Speaker(project_id=pid, label=f"speaker_{i}", name=f"Speaker {i + 1}")
            spk.gender, spk.age, spk.notes, spk.voice_id, spk.voice_locked = g, a, t, None, False
            s.add(spk)
            s.flush()
            out.append(spk.id)
        for j, seg in enumerate(segs):
            seg.speaker_id = out[j % len(out)]
        return out


def test_auto_voices_match_gender_age_tone_and_stay_distinct(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Speaker, Voice

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    ids = _speaker_set(pid, [("female", "young", "cheerful energetic"), ("male", "young", "energetic playful"), ("male", "adult", "calm warm")])
    r = client.post(f"/api/dub/v2/projects/{pid}/speakers/auto-voices", json={"dry_run": True}).json()
    assert r["dry_run"] and len(r["items"]) == 3
    r = client.post(f"/api/dub/v2/projects/{pid}/speakers/auto-voices", json={}).json()
    with session_scope() as s:
        names = {sp.id: s.get(Voice, sp.voice_id).name for sp in s.query(Speaker).filter(Speaker.id.in_(ids))}
    assert names[ids[0]] == "Sara" and names[ids[1]] == "Rohan" and names[ids[2]] == "Aarav", names
    assert len(set(names.values())) == 3  # three speakers, three different voices
    assert all(i["reasons"] for i in r["items"])


def test_auto_voices_keep_locked_and_never_share_a_voice(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Speaker, Voice

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    ids = _speaker_set(pid, [("male", "adult", "calm"), ("male", "adult", "calm")])
    with session_scope() as s:
        v = s.query(Voice).filter_by(name="Aarav").first()
        a = s.get(Speaker, ids[0])
        a.voice_id, a.voice_locked = v.id, True
    client.post(f"/api/dub/v2/projects/{pid}/speakers/auto-voices", json={})
    with session_scope() as s:
        va, vb = (s.get(Voice, s.get(Speaker, i).voice_id).name for i in ids)
    assert va == "Aarav" and vb != "Aarav"


def test_auto_voices_can_listen_again_first(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    r = client.post(f"/api/dub/v2/projects/{pid}/speakers/auto-voices", json={"redetect": True, "reset_lines": True})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items and all(i["voice"] and i["reasons"] for i in items)
    sp = client.get(f"/api/dub/v2/projects/{pid}/speakers").json()["items"][0]
    assert sp["gender"] and sp["voice_match"]["auto"] is True


def test_sound_line_switches_to_the_original_sound_when_its_text_is_cleared(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = _add_sound(pid, "[laughs]", speaker=True)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    assert _audio_of(sid)[0] == "tts"
    rev = client.get(f"/api/dub/v2/projects/{pid}/segments/{sid}").json()["revision"]
    assert client.patch(f"/api/dub/v2/projects/{pid}/segments/{sid}", json={"translation": "", "revision": rev}).status_code == 200
    assert _audio_of(sid) is None  # the voice clip is detached
    assert client.post(f"/api/dub/v2/projects/{pid}/segments/{sid}/regenerate").status_code == 200
    drain()
    got = _audio_of(sid)
    assert got and got[0] == "original"


def test_natural_rewrite_replaces_the_literal_translation(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.fakes import FakeLLM
    from app.db.base import session_scope
    from app.models import Segment

    seen = {}

    def adapt(self, lines, src, dst, glossary=None):
        seen["lines"] = lines
        return {x["id"]: "NATURAL " + x["literal"] for x in lines}

    monkeypatch.setattr(FakeLLM, "adapt_dialogue", adapt)
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    with session_scope() as s:
        texts = [x.translation for x in s.query(Segment).filter_by(project_id=pid, kind="dialogue")]
    assert texts and all(t.startswith("NATURAL ") for t in texts)
    assert all({"original", "literal", "max_chars", "gender", "age"} <= set(x) for x in seen["lines"])


def test_natural_rewrite_failure_keeps_the_literal_translation(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.base import PermanentError
    from app.connectors.fakes import FakeLLM
    from app.db.base import session_scope
    from app.models import Segment

    def boom(self, *a, **k):
        raise PermanentError("model not found")

    monkeypatch.setattr(FakeLLM, "adapt_dialogue", boom)
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    with session_scope() as s:
        segs = s.query(Segment).filter_by(project_id=pid, kind="dialogue").all()
    assert segs and all(x.translation.strip() for x in segs)


def test_gemini_rewrite_reads_ids_and_ignores_junk(monkeypatch):
    from app.connectors.real.google import Gemini

    g = Gemini.__new__(Gemini)
    monkeypatch.setattr(Gemini, "_obj", lambda self, p, a=None: {"lines": [{"id": "a", "text": " [laughs] नमस्ते "}, {"id": "b", "text": ""}, "x", {"text": "no id"}]})
    out = g.adapt_dialogue([{"id": "a", "literal": "x"}, {"id": "b", "literal": "y"}], "en", "hi")
    assert out == {"a": "नमस्ते"}


def test_two_children_do_not_get_a_grown_up_voice_or_the_same_voice():
    from app.models import Speaker, Voice
    from app.services import voice_match as vm

    def voice(i, name, age, style, langs=("hi",)):
        return Voice(id=i, provider="fake", name=name, gender="female", age=age, accent="", languages=list(langs), caps={"style": style},
                     source="library", in_account=True, tags=[])

    # multilingual voices (like the real account voices), so none of them counts as a native Hindi voice here
    cat = [voice("a", "Jessica - Playful, Bright, Warm", "young", "cute conversational youthful", langs=("hi", "en")),
           voice("b", "Sarah - Mature, Reassuring, Confident", "young", "professional entertainment", langs=("hi", "en")),
           voice("c", "Laura - Enthusiast, Quirky Attitude", "young", "sassy social_media", langs=("en",))]
    taken: set[str] = set()
    got = []
    for _ in range(2):
        spk = Speaker(gender="female", age="child", notes="excited, joyful, curious, playful")
        v, _pts, _why = vm.pick(cat, spk, "hi", taken)
        taken.add(v.id)
        got.append(v.name.split(" - ")[0])
    assert got == ["Jessica", "Laura"], got


def test_voice_tweaks_are_clamped_and_neutral_values_vanish():
    from app.audio import fx

    assert fx.clean({"pitch": 99, "tempo": "x", "bass": 0, "treble": float("nan"), "junk": 1}) == {"pitch": 6.0}
    assert fx.clean(None) == {} and fx.key({}) == "" and fx.key({"pitch": 1}) == fx.key({"pitch": 1.0}) != fx.key({"pitch": 2})
    assert fx.filters({"tempo": 1.2, "bass": 3}).startswith("rubberband=tempo=1.2000:pitch=1.000000,bass=g=3.0")


def test_a_database_from_an_older_version_gets_the_new_column(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app.db.base import Base, _add_missing_columns

    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(eng)
    with eng.begin() as c:
        c.execute(text("ALTER TABLE segments DROP COLUMN fx"))
    assert "fx" not in {x["name"] for x in inspect(eng).get_columns("segments")}
    _add_missing_columns(eng)
    _add_missing_columns(eng)  # running it again is harmless
    assert "fx" in {x["name"] for x in inspect(eng).get_columns("segments")}


def _first_voiced(client, pid):  # noqa: F811
    drain()
    return next(s for s in client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"] if s["has_audio"] and s["kind"] == "dialogue")


def test_voice_tweaks_are_instant_and_free(client, tmp_path):  # noqa: F811
    import soundfile as sf

    from app.storage.local import get_storage

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    seg = _first_voiced(client, pid)
    base = f"/api/dub/v2/projects/{pid}/segments/{seg['id']}"
    plain = client.get(f"{base}/audio-url").json()
    r = client.patch(base, json={"fx": {"pitch": 3, "tempo": 1.25, "bass": 20}, "gain_db": 3, "revision": seg["revision"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["fx"] == {"pitch": 3.0, "tempo": 1.25, "bass": 12.0} and out["gain_db"] == 3
    assert out["audio_stale"] is False and out["status"] == seg["status"] and out["active_audio_id"] == seg["active_audio_id"]  # nothing to regenerate
    saved = client.get(f"{base}/audio-url").json()
    assert saved["url"] != plain["url"] and abs(saved["duration"] - plain["duration"] / 1.25) < 0.02
    preview = client.get(f"{base}/audio-url", params={"pitch": 3, "tempo": 1.25, "bass": 12}).json()
    assert preview["url"].split("?")[0] == saved["url"].split("?")[0]  # the same cached copy
    neutral = client.get(f"{base}/audio-url", params={"pitch": 0}).json()
    assert neutral["url"].split("?")[0] == plain["url"].split("?")[0]  # asking for nothing gives the original take
    key = saved["url"].split("/files/")[1].split("?")[0]
    assert abs(sf.info(str(get_storage().path(key))).duration - plain["duration"] / 1.25) < 0.05


def test_bulk_tweaks_only_touch_the_sliders_that_moved(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    seg = _first_voiced(client, pid)
    items = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"]
    ids = [s["id"] for s in items if s["kind"] == "dialogue"]
    b = f"/api/dub/v2/projects/{pid}/segments/bulk"
    assert client.post(b, json={"ids": ids, "action": "fx", "value": {"pitch": 2}}).json()["count"] == len(ids)
    client.post(b, json={"ids": ids, "action": "fx", "value": {"treble": -4}})
    client.post(b, json={"ids": ids, "action": "gain", "value": {"value": -3}})
    now = {s["id"]: s for s in client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"]}
    assert all(now[i]["fx"] == {"pitch": 2.0, "treble": -4.0} and now[i]["gain_db"] == -3 for i in ids)
    assert now[seg["id"]]["audio_stale"] is False
    client.post(b, json={"ids": ids, "action": "fx", "value": {"reset": True}})
    assert all(s["fx"] == {} for s in client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"])
    assert client.post(b, json={"ids": ids, "action": "acting", "value": {"intensity": 3}}).json()["count"] == len(ids)
    assert all(s["delivery"].get("intensity") == 3 for s in client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"] if s["id"] in ids)


def test_remix_uses_the_tweaked_copy_and_exports_again(client, tmp_path):  # noqa: F811
    from app.storage.local import get_storage

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    seg = _first_voiced(client, pid)
    base = f"/api/dub/v2/projects/{pid}/segments/{seg['id']}"
    client.patch(base, json={"fx": {"pitch": -2}, "revision": seg["revision"]})
    r = client.post(f"/api/dub/v2/projects/{pid}/remix")
    assert r.status_code == 200 and r.json()["job_id"]
    drain()
    folder = get_storage().path(f"p/{pid}/work/fx")
    assert any(f.name.startswith(seg["id"]) for f in folder.glob("*.wav"))
    assert client.get(f"/api/dub/v2/projects/{pid}").json()["state"] == "exported"


def test_ai_service_out_of_credit_never_stops_the_dub(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.base import PermanentError
    from app.connectors.fakes import FakeLLM
    from app.pipeline import timing

    calls = {"shorten": 0, "check": 0}

    def no_credit(name):
        def f(self, *a, **k):
            calls[name] += 1
            raise PermanentError('Google rejected the request (402): "Your prepayment credits are depleted."')
        return f

    monkeypatch.setattr(FakeLLM, "shorten", no_credit("shorten"))
    monkeypatch.setattr(FakeLLM, "back_translate", no_credit("check"))
    monkeypatch.setattr(timing, "estimate_ms", lambda *a, **k: 10**6)  # every line looks far too long, so shortening is tried
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    st = client.get(f"/api/dub/v2/projects/{pid}/steps").json()
    assert calls["shorten"] >= 1, calls
    assert st["state"] in ("exported", "qc_blocked"), st["state"]  # the run reached the end instead of stopping at step 8


def _tone(path, f0, seconds=3.0):
    import numpy as np
    import soundfile as sf

    t = np.arange(int(16000 * seconds)) / 16000
    x = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 8)) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t) ** 2)
    sf.write(str(path), (x / np.abs(x).max() * 0.5).astype("float32"), 16000)
    return str(path)


def test_voice_pitch_tells_a_child_from_a_man():
    import tempfile
    from pathlib import Path

    from app.audio.pitch import median_pitch, profile_from_pitch

    with tempfile.TemporaryDirectory() as d:
        man = profile_from_pitch(median_pitch(_tone(Path(d) / "m.wav", 120)))
        woman = profile_from_pitch(median_pitch(_tone(Path(d) / "w.wav", 190)))
        child = profile_from_pitch(median_pitch(_tone(Path(d) / "c.wav", 330)))
    assert man == ("male", "adult"), man
    assert woman == ("female", "adult"), woman
    assert child == ("", "child"), child
    assert profile_from_pitch(None) == ("", "")


def test_speaker_is_judged_from_the_voice_when_the_ai_helper_is_down(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.base import PermanentError
    from app.connectors.fakes import FakeLLM
    from app.db.base import session_scope
    from app.models import Speaker
    from app.pipeline import steps_media

    def no_credit(self, *a, **k):
        raise PermanentError("Google rejected the request (402): credits are depleted.")

    monkeypatch.setattr(FakeLLM, "speaker_profile", no_credit)
    clip = _tone(tmp_path / "spk.wav", 330)
    monkeypatch.setattr(steps_media, "_voice_sample", lambda *a, **k: clip)
    monkeypatch.setattr(steps_media, "median_pitch", lambda path: 330.0)
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    with session_scope() as s:
        spk = s.query(Speaker).filter_by(project_id=pid).all()
        assert spk and all(x.age == "child" for x in spk), [(x.gender, x.age) for x in spk]
    # a speaker that was cast blind earlier is judged again on the next run
    with session_scope() as s:
        for x in s.query(Speaker).filter_by(project_id=pid):
            x.gender, x.age, x.notes = "", "", ""
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "speakers", "force": True})
    drain()
    with session_scope() as s:
        assert all(x.age == "child" for x in s.query(Speaker).filter_by(project_id=pid).all())


def test_the_ai_rewrite_is_priced_per_call_not_per_character(client, tmp_path, monkeypatch):  # noqa: F811
    """The AI helper's rate is per call. Counting characters once made one rewrite look like $1.5 and ate the project budget."""
    from app.connectors import base
    from app.connectors.fakes import FakeLLM

    seen = []
    real = base.run_connector

    def spy(conn, op, fn, **kw):
        if op == "adapt_dialogue":
            seen.append(kw.get("units"))
        return real(conn, op, fn, **kw)

    monkeypatch.setattr("app.pipeline.steps_text.run_connector", spy)
    monkeypatch.setattr(FakeLLM, "adapt_dialogue", lambda self, lines, *a, **k: {x["id"]: x["literal"] for x in lines})
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    assert seen and all(u == 1 for u in seen), seen


def test_join_two_chosen_lines_with_speaker_and_distance_checks(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    base = f"/api/dub/v2/projects/{pid}/segments"
    items = client.get(base).json()["items"]
    by_spk: dict = {}
    for it in items:
        by_spk.setdefault(it["speaker_id"], []).append(it)
    two = next(v for v in by_spk.values() if len(v) >= 2)
    other = next(v for k, v in by_spk.items() if v is not two)[0]
    # different speakers: refused
    r = client.post(f"{base}/merge-pair", json={"first": two[0]["id"], "second": other["id"]})
    assert r.status_code == 422 and r.json()["code"] == "different_speakers", r.text
    # the same line twice: refused
    assert client.post(f"{base}/merge-pair", json={"first": two[0]["id"], "second": two[0]["id"]}).status_code == 422
    # far apart: asks first, then joins when forced
    with session_scope() as s:
        late = s.get(Segment, two[1]["id"])
        late.start_ms, late.end_ms = int(two[0]["end"] * 1000) + 7000, int(two[0]["end"] * 1000) + 9000
    r = client.post(f"{base}/merge-pair", json={"first": two[1]["id"], "second": two[0]["id"]})  # order of the two picks does not matter
    assert r.status_code == 409 and r.json()["code"] == "far_apart", r.text
    r = client.post(f"{base}/merge-pair", json={"first": two[1]["id"], "second": two[0]["id"], "force": True})
    assert r.status_code == 200, r.text
    joined = r.json()
    assert joined["id"] == two[0]["id"] and joined["end"] > two[0]["end"] + 6, joined  # the earlier line keeps its id and now spans both
    assert two[0]["translation"] in joined["translation"] and two[1]["translation"] in joined["translation"]
    assert joined["audio_stale"] is True
    assert len(client.get(base).json()["items"]) == len(items) - 1


def test_a_regenerated_line_is_no_longer_marked_changed_since_approval(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sid = client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"][0]["id"]
    with session_scope() as s:  # an old approval that the text has moved on from
        seg = s.get(Segment, sid)
        seg.approved_revision, seg.revision, seg.status, seg.audio_stale = 1, 3, "approved", True
    client.post(f"/api/dub/v2/projects/{pid}/segments/{sid}/regenerate")
    drain()
    it = next(x for x in client.get(f"/api/dub/v2/projects/{pid}/segments").json()["items"] if x["id"] == sid)
    assert it["audio_stale"] is False and it["changed_since_approval"] is False, it


def test_speaker_profile_says_how_sure_it_is_and_unsure_ones_are_flagged():
    from app.connectors.base import SpeakerProfile
    from app.models import Speaker
    from app.pipeline.steps_media import store_profile

    assert SpeakerProfile(gender="Unknown", age="child", confidence="0.4").gender == ""
    assert SpeakerProfile(confidence="high").confidence == 0.0  # odd answers never crash
    s = Speaker(project_id="p", label="speaker_1", name="Speaker 2")
    store_profile(s, SpeakerProfile(gender="female", age="young", confidence=0.95, evidence="the picture shows a girl", source="ai"))
    assert s.settings["profile"]["needs_confirmation"] is False
    store_profile(s, SpeakerProfile(gender="female", age="young", confidence=0.4, source="pitch"))
    assert s.settings["profile"]["needs_confirmation"] is True  # pitch alone cannot tell a boy from a girl
    store_profile(s, SpeakerProfile(gender="", age="child", confidence=0.9, source="ai"))
    assert s.gender == "female" and s.settings["profile"]["needs_confirmation"] is True  # an unknown gender is never silently guessed


def test_changing_a_speakers_gender_marks_the_translation_and_can_redo_it(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    base = f"/api/dub/v2/projects/{pid}"
    sp = client.get(f"{base}/speakers").json()["items"][0]
    assert sp["retranslate_needed"] is False and sp["profile"]["source"] == "ai"
    other = "male" if sp["gender"] == "female" else "female"
    r = client.patch(f"{base}/speakers/{sp['id']}", json={"gender": other}).json()
    assert r["gender"] == other and r["profile"]["source"] == "manual" and r["profile"]["needs_confirmation"] is False
    assert r["retranslate_needed"] is True  # the lines were written for the old gender
    done = client.post(f"{base}/speakers/{sp['id']}/retranslate")
    assert done.status_code == 200 and done.json()["lines"] >= 1, done.text
    drain()
    with session_scope() as s:
        lines = s.query(Segment).filter_by(speaker_id=sp["id"], kind="dialogue").all()
        assert lines and all(x.translation.strip() for x in lines)  # written again
    assert client.get(f"{base}/speakers").json()["items"][0]["retranslate_needed"] is False


def test_emotion_becomes_tags_settings_and_punctuation_for_the_voice():
    from app.connectors.base import Delivery, TTSRequest
    from app.connectors.real.elevenlabs import ElevenLabsTTS
    from app.services import tone

    angry = Delivery(emotion="authoritative", intensity=3, volume="shout")
    assert tone.tags_for(angry) == ["stern", "shouting"]
    assert tone.stability(angry, True) == 0.0 and tone.stability(Delivery(emotion="neutral", intensity=1), True) == 0.5
    assert tone.stability(angry, False) < 0.3 and tone.style(angry) > 0.5
    assert tone.punctuate("अब कॉपी खोलो।", angry) == "अब कॉपी खोलो!"
    assert tone.punctuate("ठीक है।", Delivery(emotion="neutral", intensity=1)) == "ठीक है।"  # calm lines are left alone
    assert tone.tags_for(Delivery(emotion="matter-of-fact", intensity=1)) == []
    assert tone.tags_for(Delivery(emotion="hesitant", intensity=2, tags=["stuttering", "loud", "authoritative"])) == ["hesitant", "stuttering"]
    t = ElevenLabsTTS(model="eleven_v3")
    out = t.adapt_text(TTSRequest(text="अब कॉपी खोलो।", language="hi", voice_id="v", model="eleven_v3", delivery=angry))
    assert out == "[stern] [shouting] अब कॉपी खोलो!"


def test_ai_help_drops_copies_and_wrong_direction_and_explains_when_nothing_is_left(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.fakes import FakeLLM

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    base = f"/api/dub/v2/projects/{pid}/segments"
    seg = max(client.get(base).json()["items"], key=lambda x: len(x["translation"]))
    text = seg["translation"]
    calls = []

    def fake(self, t, target, lang, mode="shorten", tone="", context=None, glossary=None, n=1, hint=""):
        calls.append((mode, hint))
        return [t, text[: len(text) // 2].strip(), text[: len(text) // 2].strip(), t + " और भी बहुत कुछ"]

    monkeypatch.setattr(FakeLLM, "shorten", fake)
    r = client.post(f"{base}/{seg['id']}/script/suggest", json={"mode": "shorten"}).json()
    assert [o["text"] for o in r["options"]] == [text[: len(text) // 2].strip()]  # the copy, the duplicate and the longer one are gone
    assert r["options"][0]["est_ms"] < r["now_ms"] and r["message"] == "" and "seconds" in calls[0][1]
    r = client.post(f"{base}/{seg['id']}/script/suggest", json={"mode": "lengthen"}).json()
    assert [o["text"] for o in r["options"]] == [text + " और भी बहुत कुछ"]
    monkeypatch.setattr(FakeLLM, "shorten", lambda self, t, *a, **k: [t])  # the AI only ever repeats the line
    calls.clear()
    r = client.post(f"{base}/{seg['id']}/script/suggest", json={"mode": "rephrase"}).json()
    assert r["options"] == [] and r["message"]  # a clear reason, never a silent nothing


def test_a_service_failure_shows_its_reason_not_a_blank_server_error(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors.base import PermanentError, TransientError
    from app.services import voices as vsvc

    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    sp = client.get(f"/api/dub/v2/projects/{pid}/speakers").json()["items"][0]
    other = next(v for v in client.get("/api/dub/v2/voices").json()["items"] if v["id"] != sp["voice_id"])
    for err, status, code in ((PermanentError("voice limit reached (400)"), 502, "service_refused"), (TransientError("timeout"), 503, "service_unavailable")):
        def boom(db, v, user_id=None, e=err):
            raise e

        monkeypatch.setattr(vsvc, "ensure_in_account", boom)
        r = client.patch(f"/api/dub/v2/projects/{pid}/speakers/{sp['id']}", json={"voice_id": other["id"]})
        assert r.status_code == status and r.json()["code"] == code and r.json()["detail"], r.text
