"""Block-wise, sample-accurate multitrack mixer.

* every clip is placed at round(ms * 48) samples; overlapping lines sum (parallel lanes).
* background is ducked under dialogue from `ducks_background` tracks only (attack / release ramps).
* master gain: one static gain to the loudness target, then a look-ahead peak limiter (at most LIMIT_MAX_DB of
  gain reduction) that keeps the peak ceiling. The limiter's gain curve is worked out on the mix and applied to every
  stem alike, so the exported stems still sum to the final mix exactly. Without it, one loud laugh or shot capped
  the whole film's level (a Breaking Bad dub came out 9 dB under the web target).
  Nothing is loaded whole: 60 s blocks, streamed through soundfile.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

from app.audio import ff, loudness, repair
from app.core.timebase import SR, ms_to_samples

BLOCK = SR * 60
LIMIT_MAX_DB = 6.0  # the limiter may take peaks down by this much; beyond that the whole mix is turned down instead
LOOKAHEAD = SR * 3 // 1000  # gain starts falling 3 ms before a peak
HOLD = SR * 40 // 1000  # and stays down 40 ms after it, so it never flutters on a run of peaks
SMOOTH = SR * 3 // 1000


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
    limiter: bool = True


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
    x = repair.take(x[:, :2]) * _db(c.gain_db + (-6.0 if c.secondary else 0.0))  # flattened peaks redrawn, no edge clicks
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


def limiter_gain(x: np.ndarray, ceiling: float, before: np.ndarray | None = None, after: np.ndarray | None = None) -> np.ndarray:
    """Per-sample gain (<= 1) that keeps `x` (n, ch) under `ceiling` (linear). `before` / `after` are the samples just
    outside the block (any length up to PAD), so the curve is the same whether a file is processed in blocks or at once.
    Rule: the gain each sample needs is held over [peak - LOOKAHEAD - SMOOTH, peak + HOLD], then smoothed with a short
    moving average; the hold is wider than the average, so every peak still ends up at or under the ceiling."""
    from scipy.ndimage import minimum_filter1d, uniform_filter1d

    pad_b = before if before is not None else np.zeros((0, x.shape[1]), dtype=x.dtype)
    pad_a = after if after is not None else np.zeros((0, x.shape[1]), dtype=x.dtype)
    a = np.abs(np.concatenate([pad_b, x, pad_a])).max(axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(a, 1e-9)).astype(np.float32)
    if need.min() >= 1.0:
        return np.ones(len(x), dtype=np.float32)
    back, fwd = HOLD, LOOKAHEAD + SMOOTH  # samples after / before a peak that are held down
    size = back + fwd + 1
    # held[i] = min(need[i - back .. i + fwd]): a centred minimum, read back-shifted
    c = minimum_filter1d(np.pad(need, (back, fwd), mode="edge"), size=size, mode="nearest")
    held = c[size // 2: size // 2 + len(need)]
    g = uniform_filter1d(held, size=2 * SMOOTH + 1, mode="nearest")
    g = np.minimum(g, held)  # never above what the peak itself needs: the hold is there so this rarely bites
    return g[len(pad_b): len(pad_b) + len(x)]


PAD = HOLD + LOOKAHEAD + 2 * SMOOTH + 8  # context a block needs from its neighbours for limiter_gain


def _measure_stream(blocks) -> dict:
    """Integrated loudness of float stereo blocks streamed into ffmpeg (same ebur128 filter as loudness.measure, no
    temporary file). True peak is left out here: the gain only needs LUFS, and the true peak is measured on the final file."""
    import subprocess

    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info", "-nostats", "-f", "f32le", "-ar", str(SR), "-ac", "2",
           "-i", "pipe:0", "-af", "ebur128", "-f", "null", "-"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)  # drain stderr so ffmpeg never blocks
    t.start()
    try:
        for b in blocks:
            p.stdin.write(np.ascontiguousarray(b, dtype="<f4").tobytes())
    finally:
        p.stdin.close()
        p.wait(timeout=3600)
        t.join(60)
    return loudness.parse(b"".join(err).decode("utf-8", "replace"))


def render(length_ms: int, tracks: list[TrackSpec], clips: list[ClipSpec], bg_path: str | None, out_dir: str,
           opt: MixOptions | None = None, progress=None) -> MixResult:
    """Two passes over the same blocks. Pass 1 measures loudness and peak (streamed to ffmpeg, nothing written);
    pass 2 renders the blocks again, bit for bit the same, and writes every output once with the master gain applied.
    This avoids writing and re-reading a float copy of every stem, which used to be most of the mix time."""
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
    stem_names = [f"track_{t.id}" for t in tracks]
    names = [*stem_names, "dialogue", "bed", "me_bed", "mix"]
    bed_gain = np.float32(_db(opt.bed_gain_db))

    def blocks(bg: sf.SoundFile | None):
        """Yield (b0, b1, {name: block}) for the whole length. Deterministic: both passes get identical samples."""
        for b0 in range(0, max(total, 1), BLOCK):
            b1 = min(total, b0 + BLOCK)
            n = b1 - b0
            outs: dict[str, np.ndarray] = {}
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
                outs[f"track_{t.id}"] = tb
                dial += tb
            outs["dialogue"] = dial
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
                x = x[:n] * bed_gain
            else:
                x = np.zeros((n, 2), dtype=np.float32)
            env = duck_envelope(regions, b0, b1, opt)
            ducked = x * env[:, None]
            outs["me_bed"] = x
            outs["bed"] = ducked
            outs["mix"] = dial + ducked
            yield b0, b1, outs

    prof = loudness.get_profile(opt.profile, opt.custom_profile)
    src = "dialogue" if prof.dialogue_gated else "mix"
    measure = opt.normalize and total > 0

    # ---- pass 1: peak and loudness of the un-gained mix ------------------------------------------
    peak = 0.0

    def feed():
        nonlocal peak
        with (sf.SoundFile(bg_path) if bg_path else _NoFile()) as bg:
            for _, b1, outs in blocks(bg if bg_path else None):
                m = outs["mix"]
                peak = max(peak, float(np.abs(m).max()) if len(m) else 0.0)
                if progress:
                    progress(min(0.45, b1 / max(total, 1) * 0.45))
                yield outs[src]

    if measure:
        meas = _measure_stream(feed())
    else:
        meas = {}
        for _ in feed():
            pass

    # ---- master gain: loudness target limited by peak ceiling -------------------------------
    gain_db = 0.0
    ceil_db = prof.true_peak_max - 1.5  # margin: sample peak vs true peak (limited peaks sit right at the ceiling)
    limit = opt.limiter and opt.normalize
    if measure and meas["lufs"] > -70:
        gain_db = prof.target_lufs - meas["lufs"]
        if peak > 1e-6:
            gain_db = min(gain_db, ceil_db - 20 * np.log10(peak) + (LIMIT_MAX_DB if limit else 0.0))
    g = np.float32(_db(gain_db))
    ceiling = float(_db(ceil_db))
    limiting = limit and peak * float(g) > ceiling

    # ---- pass 2: render again and write each output once, files written side by side ------------
    res = MixResult(mix=str(out / "mix.wav"), dialogue=str(out / "dialogue.wav"), bed=str(out / "bed.wav"),
                    me_bed=str(out / "me_bed.wav"), stems={}, gain_db=float(gain_db), measured=meas, length_samples=total)

    def dst(name: str) -> Path:
        return out / (f"stem_{name[6:]}.wav" if name.startswith("track_") else f"{name}.wav")

    files: dict[str, sf.SoundFile] = {}
    try:
        for n in names:
            files[n] = sf.SoundFile(str(dst(n)), "w", SR, 2, "PCM_24")
        with ThreadPoolExecutor(max_workers=min(8, len(names))) as pool, (sf.SoundFile(bg_path) if bg_path else _NoFile()) as bg:
            def write(outs: dict, env: np.ndarray | None) -> None:
                gg = g if env is None else (g * env)[:, None]
                list(pool.map(lambda kv: files[kv[0]].write(np.clip(kv[1] * gg, -1.0, 1.0)), outs.items()))

            # one block of delay: the limiter looks a little into the next block and back into the previous one
            prev: dict | None = None
            prev_tail: np.ndarray | None = None
            for _, b1, outs in blocks(bg if bg_path else None):
                if prev is not None:
                    env = limiter_gain(prev["mix"] * g, ceiling, prev_tail, outs["mix"][:PAD] * g) if limiting else None
                    prev_tail = prev["mix"][-PAD:] * g
                    write(prev, env)
                prev = outs
                if progress:
                    progress(min(0.9, 0.45 + b1 / max(total, 1) * 0.45))
            if prev is not None:
                write(prev, limiter_gain(prev["mix"] * g, ceiling, prev_tail, None) if limiting else None)
    finally:
        for f in files.values():
            f.close()
    for n in stem_names:
        res.stems[n[6:]] = str(dst(n))
    if total > 0:
        res.final = loudness.measure(res.mix)
        if measure and res.final.get("true_peak", float("-inf")) > float("-inf"):
            meas["true_peak"] = round(res.final["true_peak"] - gain_db, 1)  # informational: same gain, so same peak minus the gain
    return res


class _NoFile:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False
