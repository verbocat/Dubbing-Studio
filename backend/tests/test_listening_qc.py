"""Final-mix listening checks, safe take repairs, tone match loop, whisper levels, firmer clean-up under dub lines."""
import numpy as np
import pytest
import soundfile as sf
from scipy import signal

from app.audio import blend, repair, stem_clean
from app.qc import mixcheck

SR = 48000
rng = np.random.default_rng(3)


def voice(secs, amp=0.3, f0=140.0):
    """Speech-like: harmonic buzz with a syllable envelope, shaped to the voice band."""
    t = np.arange(int(SR * secs)) / SR
    x = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 30))
    sos = signal.butter(2, [200, 5000], "bp", fs=SR, output="sos")
    x = signal.sosfilt(sos, x) * (0.55 + 0.45 * np.sin(2 * np.pi * 4 * t))
    return (x / np.abs(x).max() * amp).astype(np.float32)


def wav(path, x):
    sf.write(str(path), np.asarray(x, dtype=np.float32), SR, subtype="FLOAT")
    return str(path)


# ---------------------------------------------------------------- repairs


def test_declip_redraws_short_flat_tops_and_leaves_long_ones():
    x = voice(1.0, amp=1.6)
    flat = np.clip(x, -1, 1)
    runs = repair.clipped_runs(flat)
    assert runs
    y, fixed, left = repair.declip(flat)
    assert fixed + left == len(runs)
    short = [r for r in runs if r[1] - r[0] <= repair.MAX_REPAIR_RUN]
    assert fixed == len([r for r in short if r[0] >= repair.CONTEXT])
    # a redrawn top goes beyond the flat level (towards the true wave), never inside it
    s, e = short[0]
    assert np.abs(y[s:e]).max() > 1.0
    untouched = np.ones(len(x), bool)
    for s, e in runs:
        untouched[s:e] = False
    assert np.array_equal(y[untouched], flat[untouched])


def test_take_repair_keeps_a_quiet_start_and_fades_the_end():
    x = np.zeros((SR // 2, 2), np.float32)
    x[1000:] = voice(0.5, 0.3)[: SR // 2 - 1000, None]
    y = repair.take(x)
    assert np.array_equal(y[:1000], x[:1000]) and np.array_equal(y[2000:-500], x[2000:-500])
    assert abs(y[-1]).max() == 0.0
    hot = np.tile(voice(0.5, 0.3)[:, None], (1, 2))
    assert repair.hot_start(hot) and repair.take(hot)[0].max() == 0.0


def test_clicks_found_but_loud_noisy_speech_is_not_a_click():
    loud = voice(1.0, 0.95) + rng.standard_normal(SR).astype(np.float32) * 0.05  # shouted, breathy
    assert mixcheck.find_clicks(loud) == []
    c = voice(1.0, 0.1).copy()
    for k in (10000, 20000, 30000):
        c[k] = 0.8
    assert len(mixcheck.find_clicks(c)) == 3


def test_clip_glitches_gap_and_hot_end():
    x = voice(3.0, 0.3)
    x[int(1.0 * SR): int(2.2 * SR)] = 0  # 1.2 s hole in the middle
    kinds = {g[0] for g in mixcheck.clip_glitches(x)}
    assert "gap" in kinds and "hot_end" in kinds
    assert mixcheck.clip_glitches(np.zeros(SR, np.float32))[0][0] == "silent"


# ---------------------------------------------------------------- final-mix checks on a small synthetic scene


@pytest.fixture
def scene(tmp_path):
    """10 s scene: the actor speaks at 1-3 s and 5-7 s over quiet music; the dub's second line comes 0.9 s late and
    12 dB too loud, and the original voice is left in the background under it."""
    n = 10 * SR
    t = np.arange(n) / SR
    music = (0.02 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    vocals = np.zeros(n, np.float32)
    vocals[1 * SR: 3 * SR] = voice(2.0, 0.2)
    vocals[5 * SR: 7 * SR] = voice(2.0, 0.2)
    dub = np.zeros(n, np.float32)
    dub[1 * SR: 3 * SR] = voice(2.0, 0.2, f0=180)
    late = int(5.9 * SR)
    dub[late: late + 2 * SR] = voice(2.0, 0.8, f0=180)
    bed = music.copy()
    bed[5 * SR: 7 * SR] += vocals[5 * SR: 7 * SR] * 0.3  # leftover original voice
    p = {k: wav(tmp_path / f"{k}.wav", v) for k, v in
         {"original": music + vocals, "vocals": vocals, "background": music, "dialogue": dub, "bed": bed, "mix": dub + bed}.items()}
    take = wav(tmp_path / "take.wav", voice(2.0, 0.2, f0=180))
    lines = [mixcheck.MLine("a", "s1", "dialogue", 1000, 3000, take), mixcheck.MLine("b", "s1", "dialogue", 5000, 7000, take)]
    return p, lines


def test_measure_finds_late_loud_line_jump_and_bleed(scene):
    p, lines = scene
    mm = mixcheck.measure(lines, duration_ms=10000, **p)
    a, b = mm.lines
    assert abs(a.start_off_ms) <= 60 and abs(a.end_off_ms) <= 60
    assert 800 <= b.start_off_ms <= 1000
    assert b.scene_delta_db - a.scene_delta_db > 8
    assert b.bleed > a.bleed or a.bleed is None
    checks = {i["check"] for i in mixcheck.issues(mm)}
    assert {"sync_measured", "level_jump"} <= checks
    assert all(i["segment_id"] == "b" for i in mixcheck.issues(mm) if i["check"] in ("sync_measured", "level_jump"))
    card = mixcheck.scorecard(mm)
    assert card["sync_in_goal_pct (higher better)"] == 50 and card["level_jumps"] == 1


def test_speech_without_a_line_is_a_hole(scene):
    p, lines = scene
    mm = mixcheck.measure(lines[:1], duration_ms=10000, **p)
    assert mm.holes and 4500 <= mm.holes[0][0] <= 5200
    assert any(i["check"] == "speech_hole" for i in mixcheck.issues(mm))


def test_no_vendor_names_in_findings(scene):
    p, lines = scene
    text = " ".join(i["message"] + i["fix"] for i in mixcheck.issues(mixcheck.measure(lines, duration_ms=10000, **p))).lower()
    for name in ("elevenlabs", "gemini", "demucs", "centroid", "google"):
        assert name not in text


# ---------------------------------------------------------------- blend: closed-loop tone match, whisper stays quiet


def test_tone_match_loop_gets_closer_than_one_pass(monkeypatch):
    boomy = signal.sosfilt(signal.butter(2, 300, "lp", fs=SR, output="sos"), voice(4.0, 0.2)) * 4 + voice(4.0, 0.2)
    thin = signal.sosfilt(signal.butter(2, 400, "hp", fs=SR, output="sos"), voice(4.0, 0.2))
    lines = [blend.Line(f"l{i}", "s", lambda: (boomy[:, None].astype(np.float32), thin[:, None].astype(np.float32)), True) for i in range(2)]

    def err(passes):
        monkeypatch.setattr(blend, "EQ_PASSES", passes)
        look = blend.analyse(lines)[0]["s"]
        y = blend.process(boomy[:, None].astype(np.float32), look, None)
        f = blend._freqs()
        bo, by = blend._bands_db(f, blend._psd(thin)[1]), blend._bands_db(f, blend._psd(y)[1])
        ref = (blend.BANDS >= 300) & (blend.BANDS <= 3000)
        band = (blend.BANDS >= 250) & (blend.BANDS <= 4000)  # where both have real content
        return float(np.sqrt(np.mean(((bo - bo[ref].mean()) - (by - by[ref].mean()))[band] ** 2)))

    assert err(2) < err(0)


def test_whisper_keeps_its_level_only_when_the_separation_is_sure():
    look = blend.Look(level_db=-30.0)
    assert blend.line_target_db(look, -50.0) == -38.0  # not sure: old floor
    assert blend.line_target_db(look, -50.0, sure=True) == -50.0
    assert blend.line_target_db(look, -60.0, sure=True) == -50.0  # still bounded


# ---------------------------------------------------------------- background: firmer under dub lines only


def test_clean_up_is_firmer_under_dub_lines_and_leaves_music_between(tmp_path):
    n = 6 * SR
    t = np.arange(n) / SR
    music = 0.05 * np.sin(2 * np.pi * 110 * t) + 0.01 * np.sin(2 * np.pi * 1500 * t)
    v = np.zeros(n)
    v[1 * SR: 5 * SR] = voice(4.0, 0.3)
    residue = v * 0.08  # what the separation left of the voice in the background
    bg = music + residue
    st = np.stack([bg, bg], 1)
    o = wav(tmp_path / "o.wav", np.stack([music + v] * 2, 1))
    vv = wav(tmp_path / "v.wav", np.stack([v - residue] * 2, 1))
    b = wav(tmp_path / "b.wav", st)
    stem_clean.clean_background(o, vv, b, str(tmp_path / "plain.wav"))
    stem_clean.clean_background(o, vv, b, str(tmp_path / "lines.wav"), regions=[(2000, 4000)])
    plain = sf.read(str(tmp_path / "plain.wav"))[0][:, 0]
    lines = sf.read(str(tmp_path / "lines.wav"))[0][:, 0]

    def band(x, a, z, lo=600, hi=4000):
        f, p = signal.welch(x[int(a * SR): int(z * SR)], SR, nperseg=4096)
        return 10 * np.log10(p[(f >= lo) & (f < hi)].sum() + 1e-20)

    assert band(lines, 2.3, 3.7, 1700, 4000) < band(plain, 2.3, 3.7, 1700, 4000) - 6  # voice residue cut harder under the line
    assert abs(band(lines, 0.0, 0.8, 80, 200) - band(plain, 0.0, 0.8, 80, 200)) < 0.2  # music before the line untouched
    assert abs(band(lines, 2.3, 3.7, 80, 140) - band(plain, 2.3, 3.7, 80, 140)) < 1.0  # bass under the line kept


# ---------------------------------------------------------------- wired into the pipeline


def test_listening_checks_run_after_every_mix(tmp_path, caplog):
    from app.db.base import session_scope
    from app.models import QcRun
    from tests.helpers import make_project
    from tests.test_pipeline import run_pipeline

    pid = make_project(tmp_path, "ai_only")
    with caplog.at_level("WARNING", logger="pipeline"):
        status, jid = run_pipeline(pid)
    assert status == "done"
    assert not [r for r in caplog.records if "listening checks skipped" in r.getMessage()]
    with session_scope() as s:
        runs = s.query(QcRun).filter_by(project_id=pid, stage="mixcheck").count()
    assert runs >= 1
