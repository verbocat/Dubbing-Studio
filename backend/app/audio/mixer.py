"""Block-wise, sample-accurate multitrack mixer.

* every clip is placed at round(ms * 48) samples; overlapping lines sum (parallel lanes).
* background is ducked under dialogue from `ducks_background` tracks only (attack / release ramps).
* master gain is ONE static linear gain (loudness target, limited by the peak ceiling), so the exported
  stems sum to the final mix exactly. Nothing is loaded whole: 60 s blocks, streamed through soundfile.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

from app.audio import ff, loudness
from app.core.timebase import SR, ms_to_samples

BLOCK = SR * 60


@dataclass
class TrackSpec:
    id: str
    gain_db: float = 0.0
    pan: float = 0.0  # -1 left .. 1 right
    mute: bool = False
    solo: bool = False
    ducks_background: bool = True


@dataclass
class ClipSpec:
    track_id: str
    start_ms: int
    path: str
    gain_db: float = 0.0
    fade_out_ms: int = 0  # interruption cut-off / user fade
    fade_in_ms: int = 0
    secondary: bool = False  # sits behind another line (-6 dB)
    seg_id: str = ""


@dataclass
class MixOptions:
    duck_db: float = 12.0
    attack_ms: int = 40
    release_ms: int = 350
    bed_gain_db: float = 0.0
    profile: str = "web"
    custom_profile: dict | None = None
    normalize: bool = True


@dataclass
class MixResult:
    mix: str
    dialogue: str
    bed: str  # ducked bed used in the mix
    me_bed: str  # un-ducked music & effects deliverable
    stems: dict[str, str]
    gain_db: float = 0.0
    measured: dict = field(default_factory=dict)
    final: dict = field(default_factory=dict)
    length_samples: int = 0


def _pan_gains(pan: float) -> tuple[float, float]:
    a = (max(-1.0, min(1.0, pan)) + 1) * np.pi / 4
    return float(np.cos(a) * np.sqrt(2)), float(np.sin(a) * np.sqrt(2))  # unity at centre


def _db(db: float) -> float:
    return float(10 ** (db / 20))


def _load_clip(c: ClipSpec) -> np.ndarray:
    x = ff.read_wav(c.path, SR)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    x = x[:, :2] * _db(c.gain_db + (-6.0 if c.secondary else 0.0))
    if c.fade_in_ms:
        n = min(len(x), int(SR * c.fade_in_ms / 1000))
        if n:
            x[:n] *= np.linspace(0, 1, n, dtype=np.float32)[:, None]
    if c.fade_out_ms:
        n = min(len(x), int(SR * c.fade_out_ms / 1000))
        x[-n:] *= np.linspace(1, 0, n, dtype=np.float32)[:, None]
    return x


def duck_envelope(regions: list[tuple[int, int]], b0: int, b1: int, opt: MixOptions) -> np.ndarray:
    """Per-sample background gain for block [b0, b1) (samples). 1 = no duck."""
    env = np.ones(b1 - b0, dtype=np.float32)
    g = _db(-opt.duck_db)
    a, r = int(SR * opt.attack_ms / 1000), int(SR * opt.release_ms / 1000)
    t = np.arange(b0, b1)
    for s, e in regions:
        if e + r < b0 or s - a > b1:
            continue
        # trapezoid: 1 at s-a -> g at s ... g at e -> 1 at e+r
        part = np.interp(t, [s - a, s, e, e + r], [1, g, g, 1], left=1, right=1).astype(np.float32)
        np.minimum(env, part, out=env)
    return env


def render(length_ms: int, tracks: list[TrackSpec], clips: list[ClipSpec], bg_path: str | None, out_dir: str,
           opt: MixOptions | None = None, progress=None) -> MixResult:
    opt = opt or MixOptions()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    total = ms_to_samples(length_ms)
    any_solo = any(t.solo for t in tracks)
    audible = {t.id: (not t.mute) and (t.solo or not any_solo) for t in tracks}
    tmap = {t.id: t for t in tracks}

    # speech regions for ducking: dialogue-like clips on tracks that duck the background and are audible
    regions: list[tuple[int, int]] = []
    placed: dict[str, list[tuple[int, ClipSpec]]] = {t.id: [] for t in tracks}
    lengths: dict[int, int] = {}
    for c in clips:
        if c.track_id not in tmap:
            continue
        start = ms_to_samples(c.start_ms)
        placed[c.track_id].append((start, c))
        info = sf.info(c.path)
        n = int(round(info.frames * SR / info.samplerate))
        lengths[id(c)] = n
        if tmap[c.track_id].ducks_background and audible[c.track_id]:
            regions.append((start, start + n))
    regions.sort()
    cache: dict[int, np.ndarray] = {}

    def raw(name: str) -> Path:
        return out / f"_raw_{name}.wav"

    files: dict[str, sf.SoundFile] = {}

    def open_w(name: str) -> sf.SoundFile:
        files[name] = sf.SoundFile(str(raw(name)), "w", SR, 2, "FLOAT")
        return files[name]

    stem_names = [f"track_{t.id}" for t in tracks]
    for n in [*stem_names, "dialogue", "bed", "me_bed", "mix"]:
        open_w(n)
    bg = sf.SoundFile(bg_path) if bg_path else None
    peak = 0.0
    try:
        for b0 in range(0, max(total, 1), BLOCK):
            b1 = min(total, b0 + BLOCK)
            n = b1 - b0
            dial = np.zeros((n, 2), dtype=np.float32)
            for t in tracks:
                tb = np.zeros((n, 2), dtype=np.float32)
                if audible[t.id]:
                    for start, c in placed[t.id]:
                        ln = lengths[id(c)]
                        if start >= b1 or start + ln <= b0:
                            continue
                        x = cache.get(id(c))
                        if x is None:
                            x = _load_clip(c)
                            cache[id(c)] = x
                            if len(cache) > 256:
                                cache.pop(next(iter(cache)))
                        s0, s1 = max(start, b0), min(start + len(x), b1)
                        seg = x[s0 - start: s1 - start]
                        tb[s0 - b0: s1 - b0] += seg
                    l, r = _pan_gains(tmap[t.id].pan)
                    tb[:, 0] *= l * _db(tmap[t.id].gain_db)
                    tb[:, 1] *= r * _db(tmap[t.id].gain_db)
                files[f"track_{t.id}"].write(tb)
                dial += tb
            files["dialogue"].write(dial)
            if bg is not None:
                bg.seek(int(round(b0 * bg.samplerate / SR)))
                x = bg.read(n, dtype="float32", always_2d=True)
                if bg.samplerate != SR:
                    import soxr

                    x = soxr.resample(x, bg.samplerate, SR, quality="HQ")
                if x.shape[1] == 1:
                    x = np.repeat(x, 2, axis=1)
                x = x[:, :2]
                if len(x) < n:
                    x = np.pad(x, ((0, n - len(x)), (0, 0)))
                x = x[:n] * np.float32(_db(opt.bed_gain_db))
            else:
                x = np.zeros((n, 2), dtype=np.float32)
            env = duck_envelope(regions, b0, b1, opt)
            ducked = x * env[:, None]
            files["me_bed"].write(x)
            files["bed"].write(ducked)
            m = dial + ducked
            files["mix"].write(m)
            peak = max(peak, float(np.abs(m).max()) if len(m) else 0.0)
            if progress:
                progress(min(0.9, b1 / max(total, 1) * 0.9))
    finally:
        for f in files.values():
            f.close()
        if bg:
            bg.close()

    # ---- master gain: loudness target limited by peak ceiling -------------------------------
    prof = loudness.get_profile(opt.profile, opt.custom_profile)
    gain_db = 0.0
    meas = {}
    if opt.normalize and total > 0:
        src = raw("dialogue") if prof.dialogue_gated else raw("mix")
        meas = loudness.measure(str(src))
        if meas["lufs"] > -70:
            gain_db = prof.target_lufs - meas["lufs"]
            if peak > 1e-6:
                ceil_db = prof.true_peak_max - 0.5  # margin: sample peak vs true peak
                gain_db = min(gain_db, ceil_db - 20 * np.log10(peak))
    g = np.float32(_db(gain_db))
    res = MixResult(mix=str(out / "mix.wav"), dialogue=str(out / "dialogue.wav"), bed=str(out / "bed.wav"),
                    me_bed=str(out / "me_bed.wav"), stems={}, gain_db=float(gain_db), measured=meas, length_samples=total)
    for name in [*stem_names, "dialogue", "bed", "me_bed", "mix"]:
        dst = out / (f"stem_{name[6:]}.wav" if name.startswith("track_") else f"{name}.wav")
        with sf.SoundFile(str(raw(name))) as fi, sf.SoundFile(str(dst), "w", SR, 2, "PCM_24") as fo:
            while True:
                blk = fi.read(SR * 30, dtype="float32", always_2d=True)
                if not len(blk):
                    break
                fo.write(np.clip(blk * g, -1.0, 1.0))
        os.remove(raw(name))
        if name.startswith("track_"):
            res.stems[name[6:]] = str(dst)
    if total > 0:
        res.final = loudness.measure(res.mix)
    return res
