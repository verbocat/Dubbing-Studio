"""Background clean-up after voice separation: removes invented hiss and voice-hole residue, never touches real music."""
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from scipy import signal

from app.audio import stem_clean
from app.pipeline import steps_audio
from app.pipeline.steps_media import work
from app.storage.local import get_storage

SR = 48000
rng = np.random.default_rng(7)


def wav(path, x):
    sf.write(str(path), x.astype(np.float32), SR, subtype="PCM_24")
    return str(path)


def stereo(x):
    return np.stack([x, x * 0.9], axis=1)


def music(secs):
    t = np.arange(int(SR * secs)) / SR
    x = 0.2 * np.sin(2 * np.pi * 110 * t) + 0.1 * np.sin(2 * np.pi * 440 * t) + 0.05 * np.sin(2 * np.pi * 3000 * t)
    return stereo(x)


def hiss(n, lo=17000, amp=0.003):
    sos = signal.butter(8, lo, "hp", fs=SR, output="sos")
    return stereo(signal.sosfilt(sos, rng.standard_normal(n)) * amp * 10)


def voice(n, amp=0.3):
    """Speech-like: noisy buzz shaped to 300-3400 Hz, syllable envelope."""
    sos = signal.butter(4, [300, 3400], "bp", fs=SR, output="sos")
    x = signal.sosfilt(sos, rng.standard_normal(n))
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 4 * np.arange(n) / SR)
    return stereo(x / np.abs(x).max() * amp * env)


def band_db(x, lo, hi):
    f, p = signal.welch(x.mean(axis=1), SR, nperseg=4096)
    m = (f >= lo) & (f < hi)
    return 10 * np.log10(p[m].sum() + 1e-30)


def run(tmp_path, orig, voc, bg, name="out"):
    o, v, b = wav(tmp_path / "o.wav", orig), wav(tmp_path / "v.wav", voc), wav(tmp_path / "b.wav", bg)
    out = tmp_path / f"{name}.wav"
    info = stem_clean.clean_background(o, v, b, str(out))
    return sf.read(str(out), dtype="float32", always_2d=True)[0], info


def test_invented_hiss_removed_and_music_untouched(tmp_path):
    m = music(4)
    h = hiss(len(m))
    # the separator split nothing real above 16 kHz but put hiss in the background and the same hiss, inverted, in the voice
    y, info = run(tmp_path, m, -h, m + h)
    assert band_db(y, 16500, 24000) < band_db(m + h, 16500, 24000) - 15
    for lo, hi in ((80, 150), (400, 500), (2900, 3100)):
        assert abs(band_db(y, lo, hi) - band_db(m, lo, hi)) < 0.3
    assert info["version"] == stem_clean.VERSION


def test_background_equal_to_original_passes_through(tmp_path):
    m = music(3) + hiss(SR * 3, lo=200, amp=0.002)  # real broadband ambience stays when nobody is speaking
    y, _ = run(tmp_path, m, np.zeros_like(m), m)
    assert np.abs(y - m).max() < 1e-3


def test_voice_hole_residue_reduced_but_capped_and_bass_kept(tmp_path):
    n = SR * 4
    v = voice(n)
    t = np.arange(n) / SR
    bass = stereo(0.05 * np.sin(2 * np.pi * 60 * t))
    resid = voice(n, amp=0.003)  # 40 dB under the voice: separation leftovers
    bg = bass + resid
    y, _ = run(tmp_path, v + bg, v, bg)
    drop = band_db(bg, 500, 3000) - band_db(y, 500, 3000)
    assert 4 < drop <= stem_clean.RESIDUE_MAX_DB + 1.5
    assert abs(band_db(y, 50, 70) - band_db(bass, 50, 70)) < 0.5


def test_never_louder_than_input(tmp_path):
    n = SR * 3
    v, m = voice(n), music(3)
    bg = m + hiss(n, lo=12000, amp=0.01)
    y, _ = run(tmp_path, v + m, v + (bg - m) * -1, bg)
    for lo, hi in ((0, 200), (200, 2000), (2000, 8000), (8000, 24000)):
        assert band_db(y, lo, hi) <= band_db(bg, lo, hi) + 0.2


def test_blocks_match_one_pass(tmp_path, monkeypatch):
    n = int(SR * 7.3)
    v, m = voice(n), music(7.3)
    h = hiss(n)
    bg = m + h
    whole, _ = run(tmp_path, v + m, v - h, bg, "whole")
    monkeypatch.setattr(stem_clean, "BLOCK", stem_clean.HOP * 150)  # ~1.6 s blocks
    blocks, _ = run(tmp_path, v + m, v - h, bg, "blocks")
    assert whole.shape == blocks.shape == bg.shape
    assert np.abs(whole - blocks).max() < 1e-5


def test_short_and_uneven_files(tmp_path):
    tiny = music(0.02)  # shorter than one analysis window
    y, _ = run(tmp_path, tiny, np.zeros_like(tiny), tiny, "tiny")
    assert y.shape == tiny.shape
    # original 0.25 s shorter than the background: the tail is kept as it was
    m = music(2)
    cut = len(m) - SR // 4
    o, v, b = wav(tmp_path / "o2.wav", m[:cut]), wav(tmp_path / "v2.wav", np.zeros_like(m)), wav(tmp_path / "b2.wav", m)
    stem_clean.clean_background(o, v, b, str(tmp_path / "u.wav"))
    y = sf.read(str(tmp_path / "u.wav"), dtype="float32", always_2d=True)[0]
    assert len(y) == len(m)
    assert np.abs(y[cut:] - m[cut:]).max() < 1e-4


def test_sample_rate_mismatch_raises_and_leaves_no_partial_file(tmp_path):
    m = music(1)
    sf.write(str(tmp_path / "o.wav"), m, 44100)
    b, v = wav(tmp_path / "b.wav", m), wav(tmp_path / "v.wav", m)
    with pytest.raises(ValueError):
        stem_clean.clean_background(str(tmp_path / "o.wav"), v, b, str(tmp_path / "out.wav"))
    assert [p.name for p in tmp_path.iterdir() if "part" in p.name or p.name == "out.wav"] == []


def _fake_project(pid, settings=None):
    st = get_storage()
    m = music(1.5)
    h = hiss(len(m))
    for name, x in (("audio48.wav", m), ("sep/vocals.wav", -h), ("sep/background.wav", m + h)):
        wav(st.ensure_parent(work(pid, name)), x)
    return SimpleNamespace(id=pid, settings=settings or {})


def test_mix_uses_cleaned_background_and_reuses_it():
    p = _fake_project("bgclean1")
    st = get_storage()
    path = steps_audio.background_for_mix(p)
    assert path == str(st.path(steps_audio.clean_background_key(p.id)))
    first = st.path(steps_audio.clean_background_key(p.id)).stat().st_mtime_ns
    assert steps_audio.background_for_mix(p) == path  # built once, then reused
    assert st.path(steps_audio.clean_background_key(p.id)).stat().st_mtime_ns == first


def test_clean_up_can_be_switched_off_and_failure_falls_back(monkeypatch):
    st = get_storage()
    off = _fake_project("bgclean2", {"mix": {"bg_clean": False}})
    raw = str(st.path(work(off.id, "sep/background.wav")))
    assert steps_audio.background_for_mix(off) == raw
    assert steps_audio._bg_clean_version(off) == 0
    assert steps_audio._bg_clean_version(_fake_project("bgclean3")) == stem_clean.VERSION

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(stem_clean, "clean_background", boom)
    p = _fake_project("bgclean4")
    assert steps_audio.background_for_mix(p) == str(st.path(work(p.id, "sep/background.wav")))
