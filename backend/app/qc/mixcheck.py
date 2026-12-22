"""Final-mix listening checks (local, free, no service is called).

Compares the finished dub with the original, line by line, the way a dubbing QC editor listens:

* sync: does each dub line start and end with the actor's line (measured on the audio, not on the plan)?
* level: does each line sit against the scene as the actor's did (voice over background), and does the level move
  from line to line as the actor's did (no sudden jumps the original did not have)?
* tone and room: does the dub voice have the original's tonal balance and room decay?
* bleed: can the original voice still be heard in the background under a dub line?
* holes: is there original speech with no dub line over it, or a stretch where the mix goes dead?
* glitches: is a generated take cut off hot, clicking, clipped, broken by a long gap or by a noise burst?

`measure()` returns plain numbers; `issues()` turns them into QC findings; `scorecard()` boils them down to the
benchmark's handful of numbers (scripts/dub_bench.py). The same code serves the studio's QC and the benchmark.
Files are read one line at a time, or streamed in blocks, so a feature film never sits in memory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

from app.audio import blend, repair
from app.core.timebase import SR

VERSION = 1
HOP = SR // 100  # 10 ms frames
SYNC_GOAL_MS = 500  # the studio's lip-sync goal: every line starts and ends within 0.5 s of the original
JUMP_DB = 6.0  # a line-to-line level change this much bigger (or smaller) than the actor's is heard as a jump
SCENE_DB = 6.0  # a line this much louder / quieter against the scene than the actor's line (after ducking)
HOLE_MS = 1200  # original speech this long with no dub line over it
DEAD_MS = 400  # the mix goes silent this long where the original had sound
BLEED_COS = 0.55  # bed under a dub line looks this much like the original voice (spectral similarity, 0..1)
GAP_MS = 900  # a pause this long inside one generated take
NOISE_MS = 150  # a noise-like burst this long inside a take
EDGE_DB = 24.0  # a take that starts / ends within this many dB of its own level is cut off hot (a click)


@dataclass
class MLine:
    seg_id: str
    speaker: str
    kind: str
    start_ms: int
    end_ms: int
    clip: str | None = None  # the dry take as generated (for glitch checks); None = no audio
    muted: bool = False


@dataclass
class LineM:
    seg_id: str
    speaker: str
    start_ms: int
    end_ms: int
    dub_db: float | None = None  # active level of the dub in the dialogue stem
    orig_db: float | None = None  # active level of the original voice
    start_off_ms: int | None = None  # dub start - original start (+ = late)
    end_off_ms: int | None = None
    scene_delta_db: float | None = None  # (dub over bed) - (original voice over original background)
    bleed: float | None = None
    bed_vs_dub_db: float | None = None  # voice-band level of the bed under the line, relative to the dub
    bed_kept_db: float | None = None  # background level under the line in the mix vs the original background (ducking added back)
    glitches: list[tuple[str, int, str]] = field(default_factory=list)  # (kind, ms into the take, detail)
    missing: bool = False  # has a take but the mix is silent there


@dataclass
class MixM:
    lines: list[LineM]
    tone_rms_db: dict[str, float]  # per speaker: RMS difference of the 1/3-octave tone balance, dub vs original
    tone_secs: dict[str, float]  # speech seconds behind each speaker's tone figure
    room_ms: tuple[float | None, float | None]  # median decay (dub in the mix, original voice)
    holes: list[tuple[int, int]]  # original speech with no line over it (ms)
    dead: list[tuple[int, int]]  # mix silent where the original had sound (ms)
    duck_db: float = 0.0


# ---------------------------------------------------------------- reading


def _read(path: str | Path, start_ms: int, end_ms: int) -> np.ndarray:
    """Mono float32 between two times at SR (zero-padded past the ends)."""
    start_ms, end_ms = int(start_ms), int(end_ms)
    n = max(0, int((end_ms - start_ms) * SR / 1000))
    with sf.SoundFile(str(path)) as f:
        rate = f.samplerate
        a = int(start_ms * rate / 1000)
        pre = max(0, -a)
        f.seek(min(f.frames, max(0, a)))
        x = f.read(max(0, int((end_ms - start_ms) * rate / 1000) - pre), dtype="float32", always_2d=True).mean(axis=1)
    if rate != SR:
        import soxr

        x = soxr.resample(x, rate, SR, quality="HQ").astype(np.float32)
        pre = int(pre * SR / rate)
    x = np.concatenate([np.zeros(pre, np.float32), x])
    return np.pad(x, (0, max(0, n - len(x))))[:n]


def frame_db(x: np.ndarray, hop: int = HOP) -> np.ndarray:
    k = len(x) // hop
    if k < 1:
        return np.zeros(0)
    return 10 * np.log10((x[: k * hop].reshape(k, hop).astype(np.float64) ** 2).mean(axis=1) + 1e-12)


def stream_frame_db(path: str | Path, hop_ms: int = 10) -> np.ndarray:
    """10 ms frame levels (dB) of a whole file, streamed in 60 s blocks."""
    out = []
    with sf.SoundFile(str(path)) as f:
        hop = f.samplerate * hop_ms // 1000
        blk = hop * 6000
        while True:
            b = f.read(blk, dtype="float32", always_2d=True)
            if not len(b):
                break
            out.append(frame_db(b.mean(axis=1), hop))
    return np.concatenate(out) if out else np.zeros(0)


def _runs(mask: np.ndarray, min_len: int) -> list[tuple[int, int]]:
    """[start, end) index runs of True at least `min_len` long."""
    if not len(mask):
        return []
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    s, e = np.where(d == 1)[0], np.where(d == -1)[0]
    return [(int(a), int(b)) for a, b in zip(s, e) if b - a >= min_len]


def _edges(fdb: np.ndarray, thr: float, min_frames: int = 5) -> tuple[int, int] | None:
    r = _runs(fdb >= thr, min_frames)
    return (r[0][0], r[-1][1]) if r else None


# ---------------------------------------------------------------- glitches in one take

AUTO = ("hot_start", "hot_end", "declipped")  # repaired automatically in the mix (audio/repair.py): counted, not flagged


def find_clicks(m: np.ndarray) -> list[int]:
    """Sample positions of clicks: a jump in the waveform's curvature far outside what the sound around it does
    (10x the local level over 10 ms). Loud "s" sounds and shouts are noisy but not impulsive, so they do not count.
    Clicks closer than 5 ms count once."""
    from scipy.ndimage import uniform_filter1d

    if len(m) < 1000:
        return []
    d2 = np.diff(m.astype(np.float64), 2)
    loc = np.sqrt(uniform_filter1d(d2 ** 2, SR // 100 + 1)) + 1e-9
    idx = np.where((np.abs(d2) > 10 * loc) & (np.abs(d2) > 0.05))[0]
    if not len(idx):
        return []
    keep = np.concatenate([[True], np.diff(idx) > SR // 200])
    return [int(i) + 1 for i in idx[keep]]


def clip_glitches(x: np.ndarray) -> list[tuple[str, int, str]]:
    """Problems inside one generated take (mono or stereo float32 at SR)."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    out: list[tuple[str, int, str]] = []
    act = blend.active_db(m)
    if act is None or len(m) < SR // 10:
        return [("silent", 0, "The take is silent.")] if len(m) else []
    fdb = frame_db(m)
    e = 5 * SR // 1000
    for name, part, at in (("hot_start", m[:e], 0), ("hot_end", m[-e:], int(len(m) * 1000 / SR))):
        lvl = 10 * np.log10(float((part.astype(np.float64) ** 2).mean()) + 1e-12)
        if lvl > act - EDGE_DB:
            out.append((name, at, "starts in the middle of a sound" if name == "hot_start" else "is cut off in the middle of a sound"))
    runs = repair.clipped_runs(m)
    if runs:
        _, fixed, left = repair.declip(m)
        if fixed:
            out.append(("declipped", int(runs[0][0] * 1000 / SR), f"had {fixed} flattened peaks, redrawn automatically"))
        if left:
            out.append(("clipping", int(runs[0][0] * 1000 / SR), "is distorted (flattened at full volume)"))
    ck = find_clicks(m)
    if ck:
        out.append(("clicks", int(ck[0] * 1000 / SR), f"has {len(ck)} click{'s' if len(ck) > 1 else ''} or pop{'s' if len(ck) > 1 else ''}"))
    edges = _edges(fdb, act - 30)
    if edges:
        a, b = edges
        for s, t in _runs(fdb[a:b] < act - 35, GAP_MS // 10):
            out.append(("gap", (a + s) * 10, f"goes silent for {(t - s) / 100:.1f} s in the middle"))
    # noise-like burst: loud and spectrally flat for a while (static, a rasp the voice never makes)
    f, _, z = signal.stft(m, SR, nperseg=1024, noverlap=1024 - HOP)
    p = np.abs(z[(f >= 300) & (f <= 8000)]) ** 2 + 1e-14
    flat = np.exp(np.mean(np.log(p), axis=0)) / np.mean(p, axis=0)
    k = min(len(flat), len(fdb))
    noisy = (flat[:k] > 0.45) & (fdb[:k] > act - 10)
    for s, t in _runs(noisy, NOISE_MS // 10):
        out.append(("noise", s * 10, f"has a {(t - s) * 10} ms noise burst"))
    return out


# ---------------------------------------------------------------- the whole mix


def _bleed(bed: np.ndarray, voc: np.ndarray, dub: np.ndarray) -> tuple[float | None, float | None]:
    """How much the bed under a line looks like the original voice (cosine of the voice-band magnitude spectrograms
    where the original voice is active), and the bed's voice-band level relative to the dub there."""
    n = min(len(bed), len(voc), len(dub))
    if n < 2048:
        return None, None
    f, _, B = signal.stft(bed[:n], SR, nperseg=2048, noverlap=1536)
    _, _, V = signal.stft(voc[:n], SR, nperseg=2048, noverlap=1536)
    _, _, D = signal.stft(dub[:n], SR, nperseg=2048, noverlap=1536)
    band = (f >= 250) & (f <= 4000)
    B, V, D = np.abs(B[band]), np.abs(V[band]), np.abs(D[band])
    ve = (V ** 2).sum(axis=0)
    on = ve > ve.max() * 10 ** (-2.5) if ve.max() > 0 else np.zeros_like(ve, bool)
    if on.sum() < 4:
        return None, None
    b, v = B[:, on], V[:, on]
    cos = float((b * v).sum() / (np.sqrt((b ** 2).sum() * (v ** 2).sum()) + 1e-12))
    rel = 10 * np.log10(float((b ** 2).mean()) + 1e-14) - 10 * np.log10(float((D[:, on] ** 2).mean()) + 1e-14)
    return cos, float(rel)


def measure(lines: list[MLine], *, original: str, vocals: str, background: str, dialogue: str, bed: str, mix: str,
            duck_db: float = 0.0, duration_ms: int = 0) -> MixM:
    """Measure the finished mix against the original. `background` is the original (raw) separated background;
    `bed` is the background as it went into the mix (cleaned, ducked)."""
    dub_lines = sorted([ln for ln in lines if ln.clip and ln.kind == "dialogue" and not ln.muted], key=lambda ln: ln.start_ms)
    out: list[LineM] = []
    tone_o: dict[str, list] = {}
    tone_d: dict[str, list] = {}
    dec_o: list[float] = []
    dec_d: list[float] = []
    starts = [ln.start_ms for ln in dub_lines]
    heard_end = {ln.seg_id: ln.start_ms + _clip_ms(ln.clip) for ln in dub_lines}  # a take can run past its line's end
    for i, ln in enumerate(dub_lines):
        prev_end = max([min(heard_end[o.seg_id], ln.start_ms) for o in dub_lines[:i]] or [0])
        nxt = [s for s in starts[i + 1:] if s > ln.start_ms]
        w0 = max(ln.start_ms - 800, prev_end, 0)
        w1 = min(ln.end_ms + 1500, nxt[0] if nxt else ln.end_ms + 1500)
        lm = LineM(ln.seg_id, ln.speaker, ln.start_ms, ln.end_ms)
        d = _read(dialogue, w0, w1)
        lm.dub_db = blend.active_db(d)
        o = _read(vocals, ln.start_ms - 300, ln.end_ms + 300)
        lm.orig_db = blend.active_db(o[int(0.3 * SR): len(o) - int(0.3 * SR)])
        try:
            if ln.clip:
                lm.glitches = _real_gaps(clip_glitches(blend._mono(_clip(ln.clip))), o, lm.orig_db)
        except Exception:  # noqa: BLE001  an unreadable take is reported elsewhere (no_audio)
            pass
        if lm.dub_db is None:
            lm.missing = True
            out.append(lm)
            continue
        fd = frame_db(d)
        de = _edges(fd, max(lm.dub_db - 22, -60))
        o_on, o_off = ln.start_ms, ln.end_ms
        if lm.orig_db is not None:
            fo = frame_db(o)
            oe = _edges(fo, max(lm.orig_db - 20, -55))
            if oe:
                on_ms, off_ms = ln.start_ms - 300 + oe[0] * 10, ln.start_ms - 300 + oe[1] * 10
                if abs(on_ms - ln.start_ms) <= 300:
                    o_on = on_ms
                if abs(off_ms - ln.end_ms) <= 300:
                    o_off = off_ms
        if de:
            lm.start_off_ms = int(w0 + de[0] * 10 - o_on)
            lm.end_off_ms = int(w0 + de[1] * 10 - o_off)
        a, b = o_on, max(o_off, o_on + 200)
        bd = _read(bed, a, b)
        bo = _read(background, a, b)
        rms = lambda x: 10 * np.log10(float((x.astype(np.float64) ** 2).mean()) + 1e-12)  # noqa: E731
        if lm.orig_db is not None:
            lm.scene_delta_db = float((lm.dub_db - rms(bd)) - (lm.orig_db - rms(bo)))
            lm.bed_kept_db = float(rms(bd) - rms(bo) + duck_db)
            vv = _read(vocals, a, b)
            dd = _read(dialogue, a, b)
            lm.bleed, lm.bed_vs_dub_db = _bleed(bd, vv, dd)
            # tone and room: dub as heard in the mix vs the actor's voice
            dseg = _read(dialogue, a, b + 400)
            tone_d.setdefault(ln.speaker, []).append((blend._psd(dseg)[1], (b - a) / 1000))
            tone_o.setdefault(ln.speaker, []).append((blend._psd(vv)[1], (b - a) / 1000))
            dec_d += blend.decay_ms(dseg)
            dec_o += blend.decay_ms(_read(vocals, a, b + 400))
        out.append(lm)
    f = blend._freqs()
    tone: dict[str, float] = {}
    ref = (blend.BANDS >= 300) & (blend.BANDS <= 3000)
    secs: dict[str, float] = {}
    for spk in tone_d:
        secs[spk] = sum(w for _, w in tone_d[spk])
        if secs[spk] < 3.0:  # too little speech to judge a voice's tone
            continue
        po = sum(p * w for p, w in tone_o[spk]) / sum(w for _, w in tone_o[spk])
        pd = sum(p * w for p, w in tone_d[spk]) / sum(w for _, w in tone_d[spk])
        bo, bd_ = blend._bands_db(f, po), blend._bands_db(f, pd)
        keep = (blend.BANDS <= min(blend.top_hz(f, po), 10000)) & (blend.BANDS >= 100)
        diff = (bo - bo[ref].mean()) - (bd_ - bd_[ref].mean())
        tone[spk] = float(np.sqrt(np.mean(diff[keep] ** 2)))
    holes, dead = _holes(lines, vocals, original, mix, duration_ms)
    return MixM(out, tone, secs, (blend._median(dec_d), blend._median(dec_o)), holes, dead, duck_db)


def _real_gaps(gl: list[tuple[str, int, str]], orig: np.ndarray, orig_db: float | None) -> list[tuple[str, int, str]]:
    """A pause inside a take is fine where the actor paused too (lip sync places the dub's phrases on the actor's).
    `orig` is the original voice from 300 ms before the line starts."""
    if orig_db is None or not any(g[0] == "gap" for g in gl):
        return gl
    quiet = frame_db(orig) < orig_db - 25
    out = []
    for g in gl:
        if g[0] == "gap":
            c = 30 + g[1] // 10  # frames, take time -> original window
            if quiet[max(0, c - 40): c + 100].sum() >= 40:  # the actor has >= 0.4 s of pause near there
                continue
        out.append(g)
    return out


def _clip_ms(path: str | None) -> int:
    try:
        i = sf.info(str(path))
        return int(i.frames * 1000 / i.samplerate)
    except Exception:  # noqa: BLE001
        return 0


def _clip(path: str) -> np.ndarray:
    from app.audio import ff

    return ff.read_wav(path, SR)


def _holes(lines: list[MLine], vocals: str, original: str, mix: str, duration_ms: int) -> tuple[list, list]:
    """Original speech that no line covers, and stretches where the mix is dead but the original was not."""
    v = stream_frame_db(vocals)
    holes: list[tuple[int, int]] = []
    if len(v):
        act = v[v > -60]
        if len(act) > 50:
            thr = max(float(np.percentile(act, 90)) - 15, -45)
            covered = np.zeros(len(v), bool)
            for ln in lines:
                covered[max(0, ln.start_ms // 10 - 20): ln.end_ms // 10 + 20] = True
            # join speech separated by short pauses, then keep long uncovered stretches
            sp = (v > thr).astype(np.int8)
            sp = np.convolve(sp, np.ones(31), "same") > 0  # fill pauses up to 0.3 s
            for s, e in _runs(sp & ~covered, HOLE_MS // 10):
                if (v[s:e] > thr).mean() > 0.3:
                    holes.append((s * 10, e * 10))
    m = stream_frame_db(mix)
    o = stream_frame_db(original)
    k = min(len(m), len(o))
    dead = [(s * 10, e * 10) for s, e in _runs((m[:k] < -70) & (o[:k] > -50), DEAD_MS // 10)]
    return holes, dead


# ---------------------------------------------------------------- findings and scores


def jumps(mm: MixM) -> list[tuple[LineM, float]]:
    """Same-speaker neighbouring lines (under 2 s apart) whose level step differs from the actor's by > JUMP_DB."""
    out = []
    by: dict[str, list[LineM]] = {}
    for lm in mm.lines:
        if lm.dub_db is not None and lm.orig_db is not None:
            by.setdefault(lm.speaker, []).append(lm)
    for lst in by.values():
        lst.sort(key=lambda x: x.start_ms)
        for a, b in zip(lst, lst[1:]):
            if b.start_ms - a.end_ms > 2000:
                continue
            step = (b.dub_db - a.dub_db) - (b.orig_db - a.orig_db)
            if abs(step) > JUMP_DB:
                out.append((b, float(step)))
    return out


def issues(mm: MixM) -> list[dict]:
    """QC findings as dicts (area, check, severity, message, fix, segment_id, at_ms). No outside service names."""
    out: list[dict] = []

    def add(area, check, sev, msg, fix, seg=None, at=0):
        out.append({"area": area, "check": check, "severity": sev, "message": msg, "fix": fix, "segment_id": seg, "at_ms": int(at)})

    for lm in mm.lines:
        if lm.missing:
            add("mix", "line_missing", "major", "This line has a voice take but nothing is heard in the final mix.",
                "Check the track is not muted and the line gain is not at the bottom, then re-mix.", lm.seg_id, lm.start_ms)
            continue
        if lm.start_off_ms is not None and lm.end_off_ms is not None and (abs(lm.start_off_ms) > SYNC_GOAL_MS or abs(lm.end_off_ms) > SYNC_GOAL_MS):
            parts = []
            if abs(lm.start_off_ms) > SYNC_GOAL_MS:
                parts.append(f"starts {abs(lm.start_off_ms) / 1000:.1f} s {'late' if lm.start_off_ms > 0 else 'early'}")
            if abs(lm.end_off_ms) > SYNC_GOAL_MS:
                parts.append(f"ends {abs(lm.end_off_ms) / 1000:.1f} s {'late' if lm.end_off_ms > 0 else 'early'}")
            add("sync", "sync_measured", "major", f"In the final mix the voice {' and '.join(parts)} against the actor (goal: within 0.5 s).",
                "Regenerate the line or adjust its text or Speed.", lm.seg_id, lm.start_ms)
        if lm.scene_delta_db is not None:
            d = lm.scene_delta_db - mm.duck_db
            if abs(d) > SCENE_DB:
                add("mix", "scene_level", "major" if abs(d) > 10 else "minor",
                    f"This line sits {abs(d):.0f} dB {'louder' if d > 0 else 'quieter'} against the scene than the actor's line did.",
                    "Adjust the line gain, or check the speaker's other lines.", lm.seg_id, lm.start_ms)
        if lm.bleed is not None and lm.bleed > BLEED_COS and (lm.bed_vs_dub_db or -99) > -18:
            add("mix", "voice_bleed", "minor", "The original voice may still be heard faintly under this line.",
                "Listen to the line; lower the background level if it is distracting.", lm.seg_id, lm.start_ms)
        for kind, at, what in lm.glitches:
            if kind in AUTO:
                continue  # fixed automatically in the mix
            add("speech", f"glitch_{kind}", "major" if kind in ("silent", "noise") else "minor",
                f"The voice take {what} ({at / 1000:.1f} s in).", "Listen; regenerate the line if it sounds wrong.", lm.seg_id, lm.start_ms + at)
    for lm, step in jumps(mm):
        add("mix", "level_jump", "minor", f"The level jumps {abs(step):.0f} dB {'up' if step > 0 else 'down'} from the speaker's previous line, "
            "more than the actor's did.", "Adjust the line gain.", lm.seg_id, lm.start_ms)
    for s, e in mm.holes:
        add("coverage", "speech_hole", "minor", f"Original speech from {s / 1000:.1f} s to {e / 1000:.1f} s has no line over it.",
            "Add a line there, or ignore if it is background chatter.", None, s)
    late = [(lm.start_ms, lm.end_ms + 1500) for lm in mm.lines if any(i["segment_id"] == lm.seg_id and i["check"] == "sync_measured" for i in out)]
    for s, e in mm.dead:
        if any(a <= s <= b for a, b in late):
            continue  # part of a line that is already flagged as out of sync
        add("mix", "dead_air", "minor", f"The mix goes silent from {s / 1000:.1f} s to {e / 1000:.1f} s where the original had sound.",
            "Check the background level and the track mutes, then re-mix.", None, s)
    return out


def scorecard(mm: MixM, final: dict | None = None) -> dict:
    """The benchmark's numbers. Lower is better unless the name says otherwise."""
    ls = [lm for lm in mm.lines if not lm.missing]
    so = [abs(x) for lm in ls for x in (lm.start_off_ms, lm.end_off_ms) if x is not None]
    in_sync = [lm for lm in ls if lm.start_off_ms is not None and abs(lm.start_off_ms) <= SYNC_GOAL_MS and abs(lm.end_off_ms or 0) <= SYNC_GOAL_MS]
    rel = {}
    for lm in ls:
        if lm.dub_db is not None and lm.orig_db is not None:
            rel.setdefault(lm.speaker, []).append(lm.dub_db - lm.orig_db)
    dev = [abs(v - np.median(vs)) for vs in rel.values() for v in vs]
    sd = [lm.scene_delta_db - mm.duck_db for lm in ls if lm.scene_delta_db is not None]
    bl = [lm.bleed for lm in ls if lm.bleed is not None]
    gl = [g for lm in mm.lines for g in lm.glitches if g[0] not in AUTO]
    hot = [g for lm in mm.lines for g in lm.glitches if g[0] in AUTO]
    r = lambda v, n=1: None if v is None else round(float(v), n)  # noqa: E731
    out = {
        "lines": len(mm.lines),
        "lines_missing": sum(1 for lm in mm.lines if lm.missing),
        "sync_in_goal_pct (higher better)": r(100 * len(in_sync) / len(ls) if ls else None, 0),
        "sync_median_offset_ms": r(np.median(so) if so else None, 0),
        "level_jumps": len(jumps(mm)),
        "line_level_spread_db": r(np.median(dev) if dev else None),
        "scene_level_error_db": r(np.median(np.abs(sd)) if sd else None),
        "scene_level_bias_db": r(np.median(sd) if sd else None),
        "tone_diff_db": r(sum(v * mm.tone_secs[k] for k, v in mm.tone_rms_db.items()) / sum(mm.tone_secs[k] for k in mm.tone_rms_db)
                          if mm.tone_rms_db else None),
        "room_decay_dub_ms": r(mm.room_ms[0], 0),
        "room_decay_orig_ms": r(mm.room_ms[1], 0),
        "voice_bleed": r(np.median(bl) if bl else None, 2),
        "background_kept_db (higher better)": r(np.median([lm.bed_kept_db for lm in ls if lm.bed_kept_db is not None]) if ls else None),
        "glitches": len(gl),
        "take_faults_auto_repaired": len(hot),
        "speech_holes": len(mm.holes),
        "dead_air": sum(1 for i in issues(mm) if i["check"] == "dead_air"),
    }
    if final:
        out["lufs"] = r(final.get("lufs"))
        out["true_peak_db"] = r(final.get("true_peak"))
    return out
