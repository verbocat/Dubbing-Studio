"""Scene blend (app/audio/blend.py), the master limiter (mixer.limiter_gain) and full-band voice output.

All local and synthetic: no service is called."""
from __future__ import annotations

import numpy as np
import soundfile as sf
from scipy import signal

from app.audio import blend, mixer
from app.core.timebase import SR


def _voice(seconds: float, seed: int, f0: float = 130.0) -> np.ndarray:
    """Speech-like test signal: a buzzy voice in syllable bursts with short pauses and clean endings."""
    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    t = np.arange(n) / SR
    x = np.zeros(n)
    for h in range(1, 40):
        x += np.sin(2 * np.pi * f0 * h * t + rng.uniform(0, 6.28)) / h
    x += 0.05 * rng.standard_normal(n)  # breath / fricatives
    gate = np.zeros(n)
    i = 0
    while i < n:
        on = int(SR * rng.uniform(0.15, 0.35))
        gate[i: i + on] = 1.0
        i += on + int(SR * rng.uniform(0.12, 0.3))
    gate = np.convolve(gate, np.ones(96) / 96, "same")
    return (x * gate / np.abs(x).max() * 0.5).astype(np.float32)[:, None]


def _roomy(x: np.ndarray, rt60_ms: float, wet_db: float) -> np.ndarray:
    return blend.add_room(x, blend.room_ir(rt60_ms, seed=3), wet_db)[: len(x)]


def _lines(n=6, boost_low=True, dub_gain_db=12.0):
    """Original = voice in a room at a film level; dub = same kind of voice, dry, 12 dB louder, boomy."""
    out = []
    b, a = signal.butter(2, 200 / (SR / 2))
    for i in range(n):
        o = _roomy(_voice(3.0, i), 350, -8) * 0.25
        d = _voice(3.0, 100 + i)
        if boost_low:
            d = d + signal.lfilter(b, a, d, axis=0).astype(np.float32) * 1.5
        d = d / np.abs(d).max() * 0.5 * 10 ** (dub_gain_db / 20) * 0.25
        out.append(blend.Line(f"s{i}", "A", (lambda o=o, d=d: (d.astype(np.float32), o.astype(np.float32))), True))
    return out


def test_analyse_finds_room_level_and_tone():
    lines = _lines()
    looks, stats = blend.analyse(lines, "natural")
    look = looks["A"]
    assert look.wet_db is not None and look.rt60_ms > 150  # the original rang on, the dub did not
    assert look.wet_db <= blend.WET_MAX_DB  # natural never goes past the cap
    assert np.mean(look.eq[:3]) < -2  # the boom is cut
    g = blend.line_gain_db(look, stats["s0"].db_d, stats["s0"].db_o)
    assert -16 < g < -8  # the dub was 12 dB too loud
    strong, _ = blend.analyse(lines, "strong")
    assert strong["A"].wet_db > look.wet_db


def test_off_changes_nothing_and_dry_original_adds_no_room():
    assert blend.analyse(_lines(), "off") == ({}, {})
    dry = []
    for i in range(4):
        v = _voice(3.0, i)
        dry.append(blend.Line(f"d{i}", "A", (lambda v=v: (v, v * 0.3)), True))
    looks, _ = blend.analyse(dry, "natural")
    assert looks["A"].wet_db is None  # same decay as the dub: no room is invented


def test_process_matches_level_adds_tail_and_tames_bursts():
    lines = _lines(4)
    looks, stats = blend.analyse(lines, "natural")
    look = looks["A"]
    x, o = lines[0].load()
    y = blend.process(x, look, blend.line_target_db(look, stats["s0"].db_o), "natural", fade_out_ms=200)
    assert y.shape[1] == 2 and len(y) > len(x)  # room tail after the line
    assert np.isfinite(y).all()
    assert abs(blend.active_db(y[: len(x)]) - blend.active_db(o)) < 3.0  # sits at the actor's level
    burst = x.copy()
    burst[SR // 2: SR // 2 + 200] = 1.0  # a spike far above the body
    t = blend.tame_peaks(burst * 0.3)
    assert 20 * np.log10(np.abs(t).max()) <= blend.active_db(burst * 0.3) + blend.CREST_MAX_DB + 0.1


def test_air_fills_a_band_limited_voice_up_to_the_film_top(monkeypatch):
    monkeypatch.setattr(blend, "AIR_ON", True)  # the synthetic air is off by default (it sounded like static)
    rng = np.random.default_rng(0)
    full = rng.standard_normal((SR * 3, 1)).astype(np.float32) * 0.1
    b, a = signal.butter(8, 15500 / (SR / 2))
    orig = signal.lfilter(b, a, full, axis=0).astype(np.float32)  # film: up to ~16 kHz
    b, a = signal.butter(10, 11500 / (SR / 2))
    v = _voice(3.0, 5)
    dub = signal.lfilter(b, a, v, axis=0).astype(np.float32)  # voice service: stops at ~12 kHz
    o = (orig * 0.2 + v * 0.8).astype(np.float32)
    lines = [blend.Line(f"a{i}", "A", (lambda: (dub, o)), True) for i in range(3)]
    looks, _ = blend.analyse(lines, "natural")
    assert looks["A"].air_db is not None
    y = blend.process(dub, looks["A"], None, "natural")
    f, p = signal.welch(y[:, 0], SR, nperseg=4096)
    f0, p0 = signal.welch(dub[:, 0], SR, nperseg=4096)
    band = (f > 12500) & (f < 15000)
    assert 10 * np.log10(p[band].mean() / p0[band].mean()) > 10  # there is air now
    assert p[f > 21500].mean() < p[band].mean() / 100  # but never above the film's own top


def test_limiter_keeps_the_ceiling_and_blocks_equal_one_pass():
    rng = np.random.default_rng(1)
    x = (rng.standard_normal((SR * 3, 2)) * 0.1).astype(np.float32)
    x[50000] = 2.0
    x[100000:100100] = 1.5
    g = mixer.limiter_gain(x, 0.8)
    assert np.abs(x * g[:, None]).max() <= 0.8 + 1e-5
    assert g[10000] == 1.0  # quiet parts untouched
    parts = []
    for b0 in range(0, len(x), 40000):
        before, after = x[max(0, b0 - mixer.PAD): b0], x[b0 + 40000: b0 + 40000 + mixer.PAD]
        parts.append(mixer.limiter_gain(x[b0: b0 + 40000], 0.8, before if len(before) else None, after if len(after) else None))
    assert np.abs(np.concatenate(parts) - g).max() == 0.0


def test_mix_with_limiter_reaches_target_and_stems_still_sum(tmp_path):
    rng = np.random.default_rng(2)
    bg = (rng.standard_normal((SR * 10, 2)) * 0.01).astype(np.float32)
    bg[SR * 5: SR * 5 + 30] = 0.9  # one loud shot
    sf.write(tmp_path / "bg.wav", bg, SR, subtype="FLOAT")
    v = _voice(2.0, 1) * 0.3
    sf.write(tmp_path / "v.wav", v, SR, subtype="FLOAT")
    res = mixer.render(10_000, [mixer.TrackSpec("t")], [mixer.ClipSpec("t", 1000, str(tmp_path / "v.wav"))], str(tmp_path / "bg.wav"),
                       str(tmp_path / "out"), mixer.MixOptions(duck_db=4, profile="web"))
    m, _ = sf.read(res.mix, dtype="float32")
    d, _ = sf.read(res.dialogue, dtype="float32")
    b, _ = sf.read(res.bed, dtype="float32")
    assert np.abs(m - (d + b)).max() < 1e-4  # same gain curve on every stem
    assert 20 * np.log10(np.abs(m).max()) <= -1.5 - 1.5 + 0.05  # web ceiling with margin


def test_full_band_voice_falls_back_when_the_plan_refuses(monkeypatch, tmp_path):
    import httpx

    from app.connectors.base import TTSRequest
    from app.connectors.real import elevenlabs as el

    asked = []

    def handler(req: httpx.Request) -> httpx.Response:
        fmt = req.url.params.get("output_format")
        asked.append(fmt)
        if fmt == "pcm_44100":
            return httpx.Response(403, json={"detail": {"status": "output_format_not_allowed", "message": "format needs a higher tier"}})
        return httpx.Response(200, content=(np.zeros(2400, dtype="<i2")).tobytes())

    monkeypatch.setattr(el, "_client", lambda t: httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(el.ElevenLabsTTS, "_rate_refused", False)
    t = el.ElevenLabsTTS()
    req = TTSRequest(text="नमस्ते", language="hi", voice_id="v", model="eleven_v3", delivery=None, rate=1.0)
    r = t.synthesize(req, str(tmp_path / "a.wav"))
    assert asked == ["pcm_44100", "pcm_24000"] and r.duration_ms == 100
    t.synthesize(req, str(tmp_path / "b.wav"))
    assert asked[-1] == "pcm_24000" and len(asked) == 3  # remembered: no second refused call


def test_no_synthetic_air_by_default_and_nothing_above_the_film_top():
    """The air layer made noise-like hiss over every line, so a band-limited dub just stops where the film does."""
    rng = np.random.default_rng(0)
    b, a = signal.butter(8, 15500 / (SR / 2))
    orig = signal.lfilter(b, a, rng.standard_normal((SR * 3, 1)).astype(np.float32) * 0.1, axis=0).astype(np.float32)
    b, a = signal.butter(10, 11500 / (SR / 2))
    v = _voice(3.0, 5)
    dub = signal.lfilter(b, a, v, axis=0).astype(np.float32)
    o = (orig * 0.2 + v * 0.8).astype(np.float32)
    looks, _ = blend.analyse([blend.Line(f"a{i}", "A", (lambda: (dub, o)), True) for i in range(3)], "natural")
    assert looks["A"].air_db is None
    y = blend.process(dub, looks["A"], None, "natural")
    f, p = signal.welch(y[:, 0], SR, nperseg=4096)
    band = (f > 12500) & (f < 15000)
    blend.AIR_ON = True
    try:
        looks_on, _ = blend.analyse([blend.Line(f"a{i}", "A", (lambda: (dub, o)), True) for i in range(3)], "natural")
        y_on = blend.process(dub, looks_on["A"], None, "natural")
    finally:
        blend.AIR_ON = False
    p_on = signal.welch(y_on[:, 0], SR, nperseg=4096)[1]
    assert 10 * np.log10(p_on[band].mean() / p[band].mean()) > 5  # the air layer used to add hiss in this band
