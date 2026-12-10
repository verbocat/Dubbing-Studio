import numpy as np
import pytest
import soundfile as sf

from app.audio import mixer
from app.audio.mixer import ClipSpec, MixOptions, TrackSpec
from app.connectors.base import Word
from app.core.errors import ApiError
from app.core.text import strip_tags, word_diff
from app.core.timebase import SR
from app.exports import subtitles
from app.pipeline import segmenter, timing
from app.services import status


def W(t, s, e, spk="a"):
    return Word(text=t, start_ms=s, end_ms=e, speaker=spk)


def test_segment_speaker_change_and_pause():
    ws = [W("hello", 0, 400), W("there.", 450, 900), W("hi", 950, 1300, "b"), W("again", 6000, 6400, "b")]
    segs = segmenter.segment(ws)
    assert [s.speaker for s in segs] == ["a", "b", "b"]  # a long silence still starts a new segment
    assert segs[1].end_ms <= segs[2].start_ms


def test_same_speaker_lines_join_until_someone_else_speaks():
    ws = [W("Wow.", 0, 500), W("It's", 1400, 1700), W("so", 1750, 1900), W("cool.", 1950, 2400), W("Can", 3200, 3400),
          W("I", 3450, 3500), W("play?", 3550, 4000), W("Sure.", 4400, 4900, "b"), W("Okay.", 5300, 5700), W("Yes.", 6100, 6500, "b")]
    segs = segmenter.segment(ws)
    assert [(s.speaker, s.text) for s in segs] == [("a", "Wow. It's so cool. Can I play?"), ("b", "Sure."), ("a", "Okay."), ("b", "Yes.")]
    far = segmenter.segment(ws, segmenter.SegConfig(merge_gap_ms=0))  # the old behaviour is one setting away
    assert len(far) > len(segs)


def test_segment_hard_max_split():
    ws = [W(f"w{i}", i * 600, i * 600 + 500) for i in range(40)]  # 24 s continuous, no pauses
    segs = segmenter.segment(ws, segmenter.SegConfig(pause_ms=5000))
    assert all(s.end_ms - s.start_ms <= 10_000 for s in segs) and len(segs) >= 3


def test_same_speaker_never_overlaps():
    ws = [W("a", 0, 1000), W("b", 900, 1500)]
    segs = segmenter.segment(ws, segmenter.SegConfig(pause_ms=0, min_ms=0, tiny_ms=0))
    for x, y in zip(segs, segs[1:]):
        assert x.end_ms <= y.start_ms


def test_timing_ladder():
    assert timing.decide(1000, 1000, 0, supports_rate=True).action == "ok"
    assert timing.decide(1200, 1000, 0, supports_rate=True).action == "rate"
    assert timing.decide(1100, 1000, 0, supports_rate=False).action == "tempo"
    assert timing.decide(1600, 1000, 800, supports_rate=False).action == "tempo"
    assert timing.decide(1600, 1000, 800, supports_rate=False, tempo_done=True).action == "borrow"
    done = dict(supports_rate=True, rate_done=True, tempo_done=True)
    assert timing.decide(3000, 1000, 0, **done).action == "shorten"
    assert timing.decide(3000, 1000, 0, shortens_left=0, **done).action == "review"


def test_tags_stripped():
    assert strip_tags("[laughs] hello [sad] world") == "hello world"
    d = word_diff("a b c", "a x c")
    assert any(x["op"] == "insert" for x in d)


def test_subtitles_no_tags_and_limits():
    cues = subtitles.build_cues([(0, 4000, "[excited] " + "word " * 30, "s1")], "en")
    assert all("[" not in c.text for c in cues)
    assert all(len(l) <= 42 for c in cues for l in c.text.split("\n"))
    assert subtitles.to_srt(cues).startswith("1\n00:00:00,000")


def test_status_machine():
    class S: status = "draft"; status_reason = ""
    s = S()
    status.transition(s, "translated", "system")
    status.transition(s, "in_review", "system")
    with pytest.raises(ApiError):
        status.transition(s, "audio_rendered", "linguist")
    with pytest.raises(ApiError):
        status.transition(s, "rejected", "linguist")
    status.transition(s, "approved", "linguist")


def test_click_track_sync(tmp_path):
    """Impulses placed at known ms land within 1 ms; parallel lanes sum."""
    imp = np.zeros((480, 1), dtype=np.float32); imp[0] = 0.5
    p = tmp_path / "i.wav"; sf.write(p, imp, SR)
    times = [0, 1234, 5001, 9999, 20017]
    clips = [ClipSpec("t1" if i % 2 else "t2", t, str(p)) for i, t in enumerate(times)]
    r = mixer.render(21000, [TrackSpec("t1"), TrackSpec("t2")], clips, None, str(tmp_path / "o"), MixOptions(normalize=False))
    x, sr = sf.read(r.mix, dtype="float32")
    assert len(x) == int(21 * SR)
    peaks = np.nonzero(np.abs(x).max(axis=1) > 0.2)[0]
    got = sorted(set(int(round(p_ * 1000 / SR)) for p_ in peaks))
    assert got == times
    tot = sum(sf.read(s, dtype="float32")[0] for s in r.stems.values())
    assert np.allclose(tot, x, atol=1e-4)  # stems sum equals the mix
