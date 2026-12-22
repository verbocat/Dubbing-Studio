"""Scene blend: make each dub line sound as if it was recorded in the original scene (local, free, no service call).

Why: a voice service returns a clean studio voice. Laid over the original background it sounds like two recordings
stacked on top of each other. Measured on a real project (Breaking Bad scene, Dec 2026):

* level: the dub sat ~13 dB louder against the background than the actor's voice did, and the background was then
  ducked another 12 dB under it, so the scene vanished under every line and came back between lines;
* room: the actor's voice died away like a room does (decay ~240 ms); the dub stopped dead (~65 ms);
* tone: the dub had ~7 dB more boom (80-200 Hz) and ~4 dB less presence (4-8 kHz) than the actor's voice;
* air: the dub had nothing above 12 kHz while the scene went up to 16 kHz.

What this module does, per speaker, by comparing the separated original voice (vocals stem) with that speaker's dub
lines, all measured, then per line:

1. tone match: a smooth EQ curve (1/3 octave, limited) that gives the dub the original voice's tonal balance;
2. air: when the dub is band-limited below the original, a little synthetic air (harmonics of its own top octave);
3. de-essing: sharp "s" sounds that the EQ lift would exaggerate are held down;
4. level: each line is set to the level the actor spoke that line at (whisper stays quiet, shout stays loud),
   kept within a sane range around that speaker's usual level;
5. place: the speaker's left/right position in the original;
6. room: a synthetic room whose decay is fitted so the dub dies away like the original voice did.

The result is a new copy with a short room tail; the stored takes are never changed. Everything is deterministic.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Callable

import numpy as np
from scipy import signal

from app.audio import repair
from app.core.timebase import SR

VERSION = 4  # bump when the processing changes: mixes rebuild with the new blend
MODES = {"off": 0.0, "natural": 1.0, "strong": 1.5}  # scales the room and the tone match
DEFAULT_MODE = "natural"

# tone match
BANDS = np.array([100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000,
                  6300, 8000, 10000], dtype=float)
# Synthetic air (harmonics of the dub's top octave, see air()) is OFF: it is made by rectifying the voice, which gives
# noise-like hiss over every line (Dec 21, "Subandi at dance show" 45.28 s: noise-likeness 0.28 vs the actor's 0.12 and a
# clean take's 0.004; also leaked 20 dB above the film's own cutoff). With it off the dub simply stops where the film's
# top does. Set True only to experiment.
AIR_ON = False
EQ_MAX_DB = 8.0  # most a band is lifted
EQ_CUT_DB = 18.0  # most a band is cut (taking boom away is safe; lifting adds noise)
EQ_PASSES = 2
EQ_MIN_SPEECH_S = 3.0  # a speaker with less dub speech than this gets the scene-wide curve, at half strength
# level
LEVEL_RANGE = (-8.0, 6.0)  # a line's level may differ from the speaker's usual level by this much (dB)
# ... or this much when the original voice clearly dominates the scene there, so the separation cannot have lost part of
# it: a whispered line then stays a whisper (Breaking Bad: "All right, money up front" was whispered 15-23 dB under the
# speaker's usual level; the old -8 dB floor made the dub 10-21 dB too loud against the scene)
LEVEL_RANGE_SURE = (-20.0, 6.0)
SURE_DB = 4.0  # the separated voice is within this many dB of the full original over the line
# room
ROOM_MIN_EXTRA_MS = 40.0
DRY_DECAY_MS = 60.0  # a studio voice: what the decay of a dub reads when none can be measured  # the original must decay at least this much slower than the dub to add a room
WET_GRID = np.arange(-32.0, -5.0, 2.0)
WET_MAX_DB = -11.0
DEESS_MAX_DB = 6.0
CREST_MAX_DB = 15.0


@dataclass
class Look:
    """How one speaker's dub is made to sit in the scene. Plain numbers, so it can be hashed and logged."""
    eq: list[float] = field(default_factory=lambda: [0.0] * len(BANDS))  # dB per BANDS
    air_db: float | None = None  # level of the synthetic air band, None = none
    air_top_hz: float = 16000.0
    wet_db: float | None = None  # room level, None = no room
    rt60_ms: float = 0.0
    pan: float = 0.0
    width: float = 0.6  # stereo spread of the room
    level_db: float | None = None  # the speaker's usual original level (active dBFS)
    dub_db: float | None = None  # the speaker's usual dub level, before the blend

    def key(self) -> str:
        d = asdict(self)
        d = {k: ([round(x, 1) for x in v] if isinstance(v, list) else (round(v, 1) if isinstance(v, float) else v)) for k, v in d.items()}
        return hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()[:10]


@dataclass
class Line:
    """One dub line to blend. `load()` returns (dry dub clip, original voice over the line's time or None), both
    (n, ch) float32 at SR. Clips are loaded one at a time, so a feature film never sits in memory."""
    seg_id: str
    speaker: str
    load: Callable[[], tuple[np.ndarray, np.ndarray | None]]
    dialogue: bool = True


@dataclass
class _Stats:
    secs: float
    psd_d: np.ndarray
    psd_o: np.ndarray | None
    dec_d: list[float]
    dec_o: list[float]
    db_d: float | None
    db_o: float | None
    bal: float | None


# ---------------------------------------------------------------- measurement helpers


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.ndim == 2 else x


def active_db(x: np.ndarray | None) -> float | None:
    """Loudness of the voiced part (mean power of 20 ms frames within 20 dB of the loudest). Same rule as sounds.active_db."""
    if x is None or not len(x):
        return None
    m = _mono(x)
    hop = SR // 50
    k = len(m) // hop
    if k < 1:
        return None
    p = (m[: k * hop].reshape(k, hop).astype(np.float64) ** 2).mean(axis=1)
    pdb = 10 * np.log10(p + 1e-12)
    top = pdb.max()
    if top < -60:
        return None
    return float(10 * np.log10(p[pdb > top - 20].mean() + 1e-12))


def _psd(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    m = _mono(x).astype(np.float64)
    if len(m) < 4096:
        m = np.pad(m, (0, 4096 - len(m)))
    return signal.welch(m, SR, nperseg=4096)


def _bands_db(f: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Power in 1/3 octave bands around BANDS (dB)."""
    out = []
    for c in BANDS:
        sel = (f >= c / 2 ** (1 / 6)) & (f < c * 2 ** (1 / 6))
        out.append(10 * np.log10(p[sel].mean() + 1e-20) if sel.any() else -200.0)
    return np.array(out)


def top_hz(f: np.ndarray, p: np.ndarray) -> float:
    """Highest frequency that still carries real content: the last 500 Hz band within 50 dB of the 1-4 kHz level."""
    ref = 10 * np.log10(p[(f >= 1000) & (f < 4000)].mean() + 1e-20)
    top = 4000.0
    for lo in np.arange(4000, min(f[-1], 22000) - 500, 250):
        sel = (f >= lo) & (f < lo + 500)
        if 10 * np.log10(p[sel].mean() + 1e-20) > ref - 50:
            top = lo + 500
    return float(top)


def decay_ms(x: np.ndarray, hop_ms: int = 5) -> list[float]:
    """How fast speech dies away after it stops, as a reverberation time (ms for a 60 dB fall), one value per clear
    speech ending. A dry voice falls in ~50-80 ms; a voice in a room much slower."""
    m = _mono(x).astype(np.float64)
    if len(m) < SR // 4:
        return []
    b, a = signal.butter(4, [300, 4000], btype="band", fs=SR)
    m = signal.lfilter(b, a, m)
    h = SR * hop_ms // 1000
    k = len(m) // h
    e = 10 * np.log10((m[: k * h].reshape(k, h) ** 2).mean(axis=1) + 1e-14)
    e = np.convolve(e, np.ones(3) / 3, "same")
    top = np.percentile(e, 95)
    out: list[float] = []
    i = 0
    while i < k - 2:
        if e[i] > top - 12 and e[i + 1] < e[i]:
            j = i
            while j < k - 1 and e[j + 1] < e[j] + 0.3:
                j += 1
            if e[i] - e[j] > 20 and (j - i) * hop_ms >= 20:
                seg = e[i: j + 1]
                idx = np.where((seg < e[i] - 5) & (seg > e[i] - 25))[0]
                if len(idx) >= 3:
                    slope = np.polyfit(idx * hop_ms, seg[idx], 1)[0]
                    if slope < 0 and 20 <= -60 / slope <= 3000:  # beyond that it is a fade or music, not a voice ending
                        out.append(float(-60 / slope))
            i = j + 1
        else:
            i += 1
    return out


def _median(v) -> float | None:
    v = [x for x in v if x is not None and np.isfinite(x)]
    return float(np.median(v)) if v else None


# ---------------------------------------------------------------- building blocks


def eq_fir(eq_db: list[float], top: float = 20000.0, taps: int = 1023) -> np.ndarray:
    """Linear-phase FIR for a smooth curve given at BANDS (flat outside, gentle roll-off above `top`)."""
    f = np.concatenate([[0.0], BANDS, [14000.0, SR / 2]])
    g = np.concatenate([[eq_db[0]], eq_db, [eq_db[-1], eq_db[-1]]])
    grid = np.linspace(0, SR / 2, 1025)
    gd = np.interp(np.log10(np.maximum(grid, 20)), np.log10(np.maximum(f, 20)), g)
    amp = 10 ** (gd / 20)
    if top < SR / 2 - 500:  # follow the original's own bandwidth so the dub is never brighter than the film
        amp *= 1 / np.sqrt(1 + (grid / top) ** 16)
    return signal.firwin2(taps, grid, amp, fs=SR).astype(np.float32)


def _fir(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Filter each channel, delay-compensated, same length."""
    d = (len(h) - 1) // 2
    y = signal.fftconvolve(x, h[:, None], mode="full", axes=0)
    return y[d: d + len(x)].astype(np.float32)


def air(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Synthetic air for a band-limited voice: harmonics of its own top octave, kept only between lo and hi."""
    m = _mono(x).astype(np.float64)
    nyq = SR / 2
    b, a = signal.butter(4, max(lo / 2, 2000) / nyq, btype="high")
    src = signal.lfilter(b, a, m)
    gen = np.abs(src)  # full-wave rectifier: doubles the frequencies, follows the voice's own sibilance
    hi = min(hi, nyq * 0.95)
    if hi <= lo + 500:
        return np.zeros_like(x)
    b, a = signal.butter(6, [lo / nyq, hi / nyq], btype="band")
    y = signal.lfilter(b, a, gen).astype(np.float32)
    return np.repeat(y[:, None], x.shape[1], axis=1)


def deess(x: np.ndarray, max_db: float = DEESS_MAX_DB) -> np.ndarray:
    """Hold down sharp 's' sounds: where the 5-10 kHz band rises above the voice band, that band alone is turned down."""
    nyq = SR / 2
    b, a = signal.butter(2, [5000 / nyq, 10000 / nyq], btype="band")
    band = signal.filtfilt(b, a, x, axis=0)
    b2, a2 = signal.butter(2, [300 / nyq, 3000 / nyq], btype="band")
    voice = signal.filtfilt(b2, a2, x, axis=0)
    w = SR // 200  # 5 ms
    k = np.ones(w) / w
    es = np.convolve(_mono(band) ** 2, k, "same")
    ev = np.convolve(_mono(voice) ** 2, k, "same")
    over = 10 * np.log10((es + 1e-12) / (ev + 1e-12)) + 6.0  # an "s" louder than (voice - 6 dB) is too sharp
    red = np.clip(over * 0.6, 0.0, max_db)
    red = np.convolve(red, np.ones(w * 2) / (w * 2), "same")  # smooth, no zipper noise
    g = 10 ** (-red / 20)
    return (x - band * (1 - g)[:, None]).astype(np.float32)


def room_ir(rt60_ms: float, width: float = 0.6, seed: int = 7) -> np.ndarray:
    """Stereo room impulse response (unit energy): a few early reflections then a smooth exponential tail that
    loses its highs as it decays, like a real room. Deterministic for a given decay."""
    rng = np.random.default_rng(seed)
    n = int(SR * max(0.15, rt60_ms * 1.3 / 1000))
    t = np.arange(n) / SR
    pre = int(SR * 0.006)
    env = np.exp(-6.91 * t / (rt60_ms / 1000))
    ir = np.zeros((n + pre, 2))
    for ch in range(2):
        noise = rng.standard_normal(n)
        # split the tail into bright and dark parts; the bright part decays twice as fast (air absorbs highs)
        b, a = signal.butter(2, 4000 / (SR / 2))
        dark = signal.lfilter(b, a, noise)
        bright = noise - dark
        ir[pre:, ch] = dark * env + bright * env ** 2
    for ms, g in ((7, 0.5), (11, 0.35), (17, 0.3), (23, 0.22), (31, 0.18)):  # early reflections, slightly different per side
        i = pre + int(SR * ms / 1000)
        if i < len(ir):
            ir[i, 0] += g
            ir[min(len(ir) - 1, i + int(SR * 0.0013)), 1] += g
    mid, side = (ir[:, 0] + ir[:, 1]) / 2, (ir[:, 0] - ir[:, 1]) / 2
    ir = np.stack([mid + side * width, mid - side * width], axis=1)
    b, a = signal.butter(2, 180 / (SR / 2), btype="high")  # no muddy low end in the room
    ir = signal.lfilter(b, a, ir, axis=0)
    return (ir / np.sqrt((ir ** 2).sum() / 2)).astype(np.float32)


def add_room(x: np.ndarray, ir: np.ndarray, wet_db: float) -> np.ndarray:
    """Dry voice plus the room, with the tail kept (output is longer than the input by the IR length)."""
    m = _mono(x)
    wet = signal.fftconvolve(m[:, None], ir, mode="full", axes=0) * (10 ** (wet_db / 20))
    out = np.zeros((len(wet), 2), dtype=np.float32)
    out[: len(x)] = x if x.shape[1] == 2 else np.repeat(x, 2, axis=1)
    out += wet.astype(np.float32)
    return out


def _pan(x: np.ndarray, pan: float) -> np.ndarray:
    if abs(pan) < 0.02:
        return x
    a = (max(-1.0, min(1.0, pan)) + 1) * np.pi / 4
    return (x * np.array([np.cos(a), np.sin(a)], dtype=np.float32) * np.sqrt(2)).astype(np.float32)


def _fades(x: np.ndarray, in_ms: float = 4, out_ms: float = 15) -> np.ndarray:
    x = x.copy()
    for ms, head in ((in_ms, True), (out_ms, False)):
        n = min(len(x) // 3, int(SR * ms / 1000))
        if n > 1:
            r = np.linspace(0, 1, n, dtype=np.float32)[:, None]
            if head:
                x[:n] *= r
            else:
                x[-n:] *= r[::-1]
    return x


def _stereo(x: np.ndarray) -> np.ndarray:
    return np.repeat(x, 2, axis=1) if x.shape[1] == 1 else x[:, :2]


# ---------------------------------------------------------------- analysis


def _stats(ln: Line) -> _Stats:
    clip, orig = ln.load()
    _, pd = _psd(clip)
    o_ok = orig is not None and active_db(orig) is not None
    bal = None
    if o_ok and orig.ndim == 2 and orig.shape[1] == 2:
        le, ri = float((orig[:, 0] ** 2).mean()), float((orig[:, 1] ** 2).mean())
        bal = (ri - le) / (ri + le) if le + ri > 0 else None
    return _Stats(secs=len(clip) / SR, psd_d=pd, psd_o=_psd(orig)[1] if o_ok else None, dec_d=decay_ms(clip) if ln.dialogue else [],
                  dec_o=decay_ms(orig) if o_ok else [], db_d=active_db(clip), db_o=active_db(orig) if o_ok else None, bal=bal)


def _freqs() -> np.ndarray:
    return _psd(np.zeros(4096, dtype=np.float32))[0]


def analyse(lines: list[Line], mode: str = DEFAULT_MODE) -> tuple[dict[str, Look], dict[str, _Stats]]:
    """One Look per speaker from the dub lines and the original voice under them. Also returns each line's stats
    (levels), so the caller does not measure again."""
    k = MODES.get(mode, 1.0)
    if k <= 0 or not lines:
        return {}, {}
    f = _freqs()
    stats = {ln.seg_id: _stats(ln) for ln in lines}
    by: dict[str, list[Line]] = {}
    for ln in lines:
        by.setdefault(ln.speaker, []).append(ln)

    def spectra(group: list[Line]):
        """Speech-time-weighted average spectra of the original voice and of the dub."""
        d = [(stats[ln.seg_id].psd_d, stats[ln.seg_id].secs) for ln in group if ln.dialogue]
        o = [(stats[ln.seg_id].psd_o, stats[ln.seg_id].secs) for ln in group if ln.dialogue and stats[ln.seg_id].psd_o is not None]
        if not o or not d:
            return None
        avg = lambda v: sum(p * w for p, w in v) / sum(w for _, w in v)  # noqa: E731
        return avg(o), avg(d), sum(w for _, w in d)

    def curve(sp) -> tuple[np.ndarray, float, float]:
        po, pd, _ = sp
        bo, bd = _bands_db(f, po), _bands_db(f, pd)
        ref = (BANDS >= 300) & (BANDS <= 3000)
        diff = (bo - bo[ref].mean()) - (bd - bd[ref].mean())
        dtop = top_hz(f, pd)
        keep = BANDS <= dtop * 0.85
        diff[~keep] = diff[keep][-1] if keep.any() else 0.0  # nothing to shape where the dub has no sound
        diff = np.convolve(np.pad(diff, 1, mode="edge"), [0.25, 0.5, 0.25], "valid")  # smooth neighbours
        eq = np.clip(diff, -EQ_CUT_DB, EQ_MAX_DB)
        # closed loop: the filter's real response (smoothing, band overlap) leaves some of the difference in place, so
        # measure what the dub's spectrum would be through the filter and correct the rest (benchmark: tone diff -1 dB)
        top_f = min(top_hz(f, po), 20000.0)  # process() follows the film's own top the same way
        for _ in range(EQ_PASSES):
            h = np.abs(np.fft.rfft(eq_fir(list(eq), top_f), 2 * (len(f) - 1))) ** 2
            bd2 = _bands_db(f, pd * h[: len(f)])
            rest = (bo - bo[ref].mean()) - (bd2 - bd2[ref].mean())
            rest[~keep] = 0.0
            eq = np.clip(eq + 0.8 * rest, -EQ_CUT_DB, EQ_MAX_DB)
        return eq, dtop, top_hz(f, po)

    everyone = spectra(lines)
    if everyone is None:
        return {}, stats
    scene_eq, scene_dtop, otop = curve(everyone)
    looks: dict[str, Look] = {}
    for spk, group in by.items():
        sp = spectra(group)
        if sp and sp[2] >= EQ_MIN_SPEECH_S:
            eq, dtop, _ = curve(sp)
            po, pd = sp[0], sp[1]
        else:
            eq, dtop = scene_eq * 0.5, scene_dtop
            po, pd = everyone[0], everyone[1]
        look = Look(eq=[float(v) for v in eq * min(1.0, k)], air_top_hz=float(min(otop, 20000.0)))
        b = _median([stats[ln.seg_id].bal for ln in group])
        look.pan = float(np.clip(b, -0.35, 0.35)) if b is not None and abs(b) > 0.08 else 0.0
        look.level_db = _median([stats[ln.seg_id].db_o for ln in group if ln.dialogue])
        look.dub_db = _median([stats[ln.seg_id].db_d for ln in group if ln.dialogue])
        if AIR_ON and otop - dtop > 1500:  # air only when the dub stops clearly below the film's own top
            ref_o = 10 * np.log10(po[(f >= 1000) & (f < 4000)].mean() + 1e-20)
            band_o = 10 * np.log10(po[(f >= dtop) & (f < otop)].mean() + 1e-20)
            look.air_db = float(min(band_o - ref_o, -24.0))  # the original's air relative to its voice band, never loud
        looks[spk] = look

    # room fitted on the dub itself: the wet level whose decay matches the original's
    talk = {ln.seg_id for ln in lines if ln.dialogue}  # laughs and screams ring on longer than speech: leave them out
    o_all = [v for sid, s in stats.items() if sid in talk for v in s.dec_o]
    d_all = [v for s in stats.values() for v in s.dec_d]
    o_dec = _median(o_all) if len(o_all) >= 3 else None  # too few speech endings to judge the room: leave it dry
    d_dec = _median(d_all) if len(d_all) >= 3 else DRY_DECAY_MS  # too quick to measure = dry
    if o_dec and d_dec and o_dec - d_dec > ROOM_MIN_EXTRA_MS:
        rt = float(np.clip(o_dec * 1.1, 150.0, 1500.0))
        ir = room_ir(rt)
        probe = sorted((ln for ln in lines if ln.dialogue), key=lambda ln: -len(stats[ln.seg_id].dec_d))[:10]
        clips = [ln.load()[0] for ln in probe]
        best, err = None, 1e9
        for w in WET_GRID:
            got = _median([v for c in clips for v in decay_ms(add_room(c, ir, float(w)))])
            if got is not None and abs(got - o_dec) < err:
                best, err = float(w), abs(got - o_dec)
        if best is not None:
            # the separated voice keeps a little extra smear from the separation itself, so the measured decay is an upper
            # bound: natural stops at WET_MAX_DB, strong goes ~3.5 dB further
            best = min(WET_MAX_DB, best) + 20 * np.log10(k)
            for look in looks.values():
                look.wet_db, look.rt60_ms = round(best, 1), round(rt, 0)
    return looks, stats


def line_target_db(look: Look, orig_db: float | None, sure: bool = False) -> float | None:
    """The level (active dBFS) the dub line should have: where the actor's line sat against the background, kept
    within LEVEL_RANGE of the speaker's usual level (a line the separation got wrong cannot go silent or blare).
    `sure`: the original voice dominates the scene over this line (see SURE_DB), so the wider LEVEL_RANGE_SURE applies."""
    if look.level_db is None:
        return None
    rng = LEVEL_RANGE_SURE if sure else LEVEL_RANGE
    return look.level_db if orig_db is None else look.level_db + float(np.clip(orig_db - look.level_db, *rng))


def line_gain_db(look: Look, clip_db: float | None, orig_db: float | None) -> float:
    """dB to add to the dry clip so it sits at line_target_db (before tone changes)."""
    target = line_target_db(look, orig_db)
    if clip_db is None or target is None:
        return 0.0
    return float(np.clip(target - clip_db, -30.0, 20.0))


def process(x: np.ndarray, look: Look, target_db: float | None, mode: str = DEFAULT_MODE, ir: np.ndarray | None = None,
            fade_in_ms: int = 0, fade_out_ms: int = 0) -> np.ndarray:
    """The blended copy of one dry clip (stereo float32, with room tail). `target_db` is the level the voice should
    end at (active dBFS, measured after the tone match, before the room), None = keep its level. A line's own fades
    (an interrupted line's cut-off) are applied to the voice before the room, so the room rings on after the cut."""
    k = MODES.get(mode, 1.0)
    y = _stereo(_fades(repair.declip(x.astype(np.float32))[0], max(4, fade_in_ms), max(15, fade_out_ms)))
    if k <= 0:
        return y
    if any(abs(v) > 0.05 for v in look.eq) or look.air_top_hz < SR / 2 - 500:
        y = _fir(y, eq_fir(look.eq, look.air_top_hz if look.air_db is None else 20000.0))
    if look.air_db is not None:
        lo = max(9000.0, min(look.air_top_hz - 1000, 11500.0))
        a = air(y, lo, look.air_top_hz)
        ref = np.sqrt(np.mean(_bandpass(y, 1000, 4000) ** 2) + 1e-20)
        cur = np.sqrt(np.mean(a ** 2) + 1e-20)
        if cur > 1e-9:
            y = y + a * float(ref / cur * 10 ** (look.air_db / 20))
        y = _fir(y, eq_fir([0.0] * len(BANDS), look.air_top_hz))
    y = deess(y)
    now = active_db(y)
    gain_db = float(np.clip(target_db - now, -30.0, 20.0)) if (target_db is not None and now is not None) else 0.0
    y = _pan(y * np.float32(10 ** (gain_db / 20)), look.pan)
    y = tame_peaks(y)
    if look.wet_db is not None and look.rt60_ms > 0:
        y = add_room(y, ir if ir is not None else room_ir(look.rt60_ms, look.width), look.wet_db)
        n = int(SR * 0.03)  # end the tail softly
        y[-n:] *= np.linspace(1, 0, n, dtype=np.float32)[:, None]
    return y.astype(np.float32)


def tame_peaks(x: np.ndarray, crest_db: float = CREST_MAX_DB) -> np.ndarray:
    """Clip gain riding, as a dialogue editor does: a burst that sticks out far above the line's own level (a
    generated laugh can peak 19 dB over its body; speech ~13 dB) is brought down to `crest_db` over it. Otherwise one
    laugh sets the ceiling for the whole film's loudness."""
    from app.audio.mixer import limiter_gain

    a = active_db(x)
    if a is None:
        return x
    return (x * limiter_gain(x, float(10 ** ((a + crest_db) / 20)))[:, None]).astype(np.float32)


def _bandpass(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    b, a = signal.butter(2, [lo / (SR / 2), hi / (SR / 2)], btype="band")
    return signal.lfilter(b, a, _mono(x))
