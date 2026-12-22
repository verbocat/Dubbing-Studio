"""Laughs, screams and other vocal sounds are performed by the dub voice, cut to their slot and levelled to the dub."""
from types import SimpleNamespace

import numpy as np

from app.audio import ff
from app.services import sounds
from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401
from tests.test_extras import _audio_of

SR = ff.SR


def _tone(db: float, sec: float) -> np.ndarray:
    t = np.arange(int(SR * sec)) / SR
    return (np.sin(2 * np.pi * 220 * t) * np.sqrt(2) * 10 ** (db / 20)).astype(np.float32)[:, None]


def test_vocal_sounds_are_dubbed_by_default_and_rules_still_win():
    assert sounds.rule_for("[laughs]", {}) == "dub"
    assert sounds.rule_for("(screaming)", None) == "dub"
    assert sounds.rule_for("[music]", {}) == "leave"
    assert sounds.rule_for("[applause]", {}) == "leave"
    assert sounds.rule_for("[laughs]", {"laughs": "leave"}) == "leave"
    assert sounds.rule_for("[laughs]", {"default": "leave"}) == "leave"
    assert sounds.tag_of("(laughs)") == "[laughs]"


def test_sound_text_fills_the_slot_but_keeps_written_lines():
    short = sounds.tts_text("[laughs]", 1200)
    long = sounds.tts_text("[laughs]", 8000)
    assert short == "[laughs] ha ha ha"
    assert long.startswith("[laughs]") and long.count("ha ha ha") == sounds.MAX_REPEATS
    assert sounds.tts_text("[screaming]", 2500).startswith("[screams] Aaaah!")
    assert sounds.tts_text("[laughs] हा हा", 5000) == "[laughs] हा हा"  # someone wrote it out: left alone
    assert sounds.tts_text("[sighs]", 9000) == "[sighs] haah..."  # a sigh is one sigh, however long the slot


def test_a_long_ai_sound_is_cut_at_its_slot(tmp_path):
    p = tmp_path / "laugh.wav"
    ff.write_wav(p, _tone(-12, 4.0))
    assert sounds.fit_clip(p, 2000, 300) == 2300
    assert abs(ff.duration_ms(p) - 2300) < 30
    assert sounds.fit_clip(p, 3000, 0) is None  # already fits: untouched


def test_levelling_puts_the_sound_on_the_dub_scale(tmp_path):
    # original: speaker's dialogue at -10 dB, their laugh 6 dB softer (-16). Dub dialogue sits at -20 dB.
    vocals = np.concatenate([_tone(-10, 2), _tone(-16, 2), _tone(-10, 2)])
    ff.write_wav(tmp_path / "vocals.wav", vocals)
    files = {}
    for name, db in (("d1", -20), ("d2", -20), ("ai", -12), ("orig", -16)):
        files[name] = tmp_path / f"{name}.wav"
        ff.write_wav(files[name], _tone(db, 1.5))
    seg = lambda i, kind, a, s, e: SimpleNamespace(id=i, kind=kind, active_audio_id=a, speaker_id="S", status="approved", start_ms=s, end_ms=e)  # noqa: E731
    segs = [seg("d1", "dialogue", "d1", 0, 2000), seg("ai", "effort_non_speech", "ai", 2000, 4000), seg("d2", "dialogue", "d2", 4000, 6000)]
    g = sounds.level_gains(segs, lambda s: files[s.active_audio_id], tmp_path / "vocals.wav")
    assert abs(g["ai"] - (-14)) < 0.5  # -20 + (-6) = -26 target; the AI laugh came out at -12
    segs[1].active_audio_id = "orig"  # an original laugh kept on purpose is levelled too
    g = sounds.level_gains(segs, lambda s: files[s.active_audio_id], tmp_path / "vocals.wav")
    assert abs(g["ai"] - (-10)) < 0.5  # -26 target; the original sat at -16
    assert "d1" not in g  # dialogue is never touched


def _add(pid, reason, active_original):
    from app.db.base import session_scope
    from app.models import Segment, SegmentAudio, Speaker

    with session_scope() as s:
        spk = s.query(Speaker).filter_by(project_id=pid).first()
        seg = Segment(project_id=pid, idx=99, start_ms=1000, end_ms=2600, text="[laughs]", translation="", speaker_id=spk.id,
                      kind="effort_non_speech", status="approved", audio_stale=False, status_reason=reason)
        s.add(seg)
        s.flush()
        if active_original:
            from app.services.common import pkey
            from app.storage.local import get_storage

            key = pkey(pid, "seg", seg.id, "orig.wav")
            ff.write_wav(get_storage().ensure_parent(key), _tone(-16, 1.6))
            s.add(SegmentAudio(id="orig" + seg.id[:12], segment_id=seg.id, storage_key=key, source="original", duration_ms=1600,
                               provider="original", meta={"kept_from": "vocals"}))
            seg.active_audio_id = "orig" + seg.id[:12]
        return seg.id


def _project(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})
    drain()
    return pid


def test_an_old_kept_original_laugh_is_dubbed_in_the_speakers_voice(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    pid = _project(client, tmp_path)
    sid = _add(pid, "non-speech: leave", active_original=True)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={})  # a plain re-run notices the sound to dub
    drain()
    got = _audio_of(sid)
    assert got and got[0] == "tts" and got[1] == "fake"
    assert got[2] <= 1600 + sounds.TAIL_MS + 30  # never longer than its slot plus the free gap
    with session_scope() as s:
        seg = s.get(Segment, sid)
        assert seg.translation == "[laughs]" and seg.status == "audio_rendered" and not sounds.auto_upgradable(seg, {})


def test_a_laugh_someone_chose_to_keep_stays_original(client, tmp_path):  # noqa: F811
    pid = _project(client, tmp_path)
    sid = _add(pid, "non-speech: keep original", active_original=True)
    client.post(f"/api/dub/v2/projects/{pid}/jobs", json={"from_step": "voice", "force": True})
    drain()
    assert _audio_of(sid)[0] == "original"


def test_regenerating_a_line_also_voices_that_speakers_laughs(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    pid = _project(client, tmp_path)
    sid = _add(pid, "non-speech: dub", active_original=True)
    with session_scope() as s:
        seg = s.get(Segment, sid)
        seg.translation = "[laughs]"
        other = s.query(Segment).filter(Segment.project_id == pid, Segment.speaker_id == seg.speaker_id, Segment.kind == "dialogue").first().id
    client.post(f"/api/dub/v2/projects/{pid}/segments/{other}/regenerate")
    drain()
    assert _audio_of(sid)[0] == "tts"


def test_clearing_a_sound_line_marks_it_as_kept(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Segment

    pid = _project(client, tmp_path)
    sid = _add(pid, "non-speech: dub", active_original=False)
    with session_scope() as s:
        s.get(Segment, sid).translation = "[laughs]"
    rev = client.get(f"/api/dub/v2/projects/{pid}/segments/{sid}").json()["revision"]
    r = client.patch(f"/api/dub/v2/projects/{pid}/segments/{sid}", json={"translation": "", "revision": rev})
    assert r.status_code == 200
    with session_scope() as s:
        seg = s.get(Segment, sid)
        assert not sounds.auto_upgradable(seg, {})
