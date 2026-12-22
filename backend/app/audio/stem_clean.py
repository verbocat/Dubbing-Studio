"""Background clean-up after voice separation (local, free, no service is called).

The voice separator (Demucs) leaves two kinds of noise in the background track that the dub then exposes:

1. hiss the original never had. Measured on a real project: above the original's top frequency (~16 kHz for most
   web video) the separated background carried a steady hiss about 20 dB louder than the original. In quiet scenes
   it is the loudest part of the background and is heard as static.
2. noisy leftovers where a voice was carved out. Under speech the background is a thin, noise-like residue
   (and a little of the original voice). With the original voice gone, that residue is heard as a gritty layer.

Both are found by comparing three files the project already has: the original audio, the separated voice and the
separated background. Rules, per frequency and moment (STFT bin):

* the background is a PART of the original, so it is never allowed to be louder than the original there
  (kills invented hiss and anti-phase garbage, leaves real music untouched: there the two are equal);
* where the original voice is far louder than the background, what is left in the background is mostly
  separation residue, so it is turned down a little (6 dB margin, half the excess, at most 10 dB; never below
  150 Hz so bass and drums keep their weight).

Under dub lines (VERSION 2): where a dub line will play, the original voice must be gone completely (a dub with the
actor still murmuring underneath is the classic sign of a cheap dub), so there the residue rule is stronger: no
margin, full excess, at most 20 dB. Outside dub lines the gentle rule stays, so music between lines is untouched.
Measured on the benchmark (scripts/dub_bench.py): see the docstring of UNDER_LINES.

It only ever turns sound DOWN, never adds. Gains are smoothed over neighbouring bins and frames so the clean-up
itself does not add "musical noise". Files are streamed in blocks (with overlap) so hour-long videos never sit in
memory, and the result equals processing the file in one go.
"""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal
from scipy.ndimage import uniform_filter

VERSION = 2  # bump when the rules change: mixes rebuild with the new clean-up

N_FFT = 2048
HOP = 512
EPS = 1e-7  # ~ -140 dB: below any real content, so empty bins are left alone
RESIDUE_MARGIN_DB = 6.0
RESIDUE_SLOPE = 0.5
RESIDUE_MAX_DB = 10.0
RESIDUE_MIN_HZ = 150.0
FLOOR_DB = -40.0
# under dub lines: (margin dB, slope, max dB)
UNDER_LINES = (0.0, 1.0, 20.0)
LINE_PAD_MS = 120  # the stronger rule starts this long before a line and ends this long after it (ramped)
SMOOTH = (3, 5)  # bins x frames
BLOCK = HOP * 2800  # ~30 s per block; a multiple of HOP so every block shares one frame grid
PAD = 8 * HOP  # context on each side of a block; covers window + smoothing


def _mag(z: np.ndarray) -> np.ndarray:
    """Channel-shared magnitude (channels, bins, frames) -> (bins, frames). One gain for both channels keeps the stereo image."""
    return np.sqrt(np.mean(np.abs(z) ** 2, axis=0))


def gains_db(o: np.ndarray, b: np.ndarray, v: np.ndarray, freqs: np.ndarray, lines: np.ndarray | None = None) -> np.ndarray:
    """Per-bin gain in dB (<= 0) for the background, from magnitudes of original `o`, background `b`, voice `v`.
    `lines` (per frame, 0..1) says where a dub line plays: there the stronger UNDER_LINES rule is blended in."""
    clamp = 20 * np.log10(np.minimum(1.0, (o + EPS) / (b + EPS)))
    ratio = 20 * np.log10((v + EPS) / (b + EPS))
    resid = -np.clip((ratio - RESIDUE_MARGIN_DB) * RESIDUE_SLOPE, 0.0, RESIDUE_MAX_DB)
    if lines is not None and lines.any():
        m, k, mx = UNDER_LINES
        strong = -np.clip((ratio - m) * k, 0.0, mx)
        resid = resid * (1 - lines[None, :]) + strong * lines[None, :]
    resid[freqs < RESIDUE_MIN_HZ, :] = 0.0
    g = np.maximum(np.minimum(clamp, resid), FLOOR_DB)
    return np.minimum(uniform_filter(g, size=SMOOTH, mode="nearest"), 0.0)


def _stft(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    f, _, z = signal.stft(x.T, sr, nperseg=N_FFT, noverlap=N_FFT - HOP)
    return f, z


def line_weights(regions: list[tuple[int, int]] | None, start: int, frames: int, sr: int) -> np.ndarray | None:
    """Per STFT frame of a block starting at sample `start`: 1 inside a dub line (padded), 0 outside, ramped."""
    if not regions:
        return None
    t = (start + np.arange(frames) * HOP) * 1000.0 / sr  # frame centres (ms)
    w = np.zeros(frames)
    for a, b in regions:
        if b + LINE_PAD_MS < t[0] or a - LINE_PAD_MS > t[-1]:
            continue
        w = np.maximum(w, np.interp(t, [a - LINE_PAD_MS, a, b, b + LINE_PAD_MS], [0, 1, 1, 0], left=0, right=0))
    return w


def clean_block(orig: np.ndarray, vocals: np.ndarray, bg: np.ndarray, sr: int, regions: list[tuple[int, int]] | None = None,
                start: int = 0) -> np.ndarray:
    """Clean one block of audio, all (samples, channels) float32 of equal shape. `start` is the block's first sample
    in the file (for `regions`, the dub lines in ms)."""
    n = len(bg)
    if n < N_FFT:  # very short file: pad so one full analysis window fits, trim afterwards
        orig, vocals, bg = (np.pad(x, ((0, N_FFT - n), (0, 0))) for x in (orig, vocals, bg))
    f, B = _stft(bg, sr)
    _, O = _stft(orig, sr)
    _, V = _stft(vocals, sr)
    g = 10 ** (gains_db(_mag(O), _mag(B), _mag(V), f, line_weights(regions, start, B.shape[-1], sr)) / 20)
    _, y = signal.istft(B * g[None], sr, nperseg=N_FFT, noverlap=N_FFT - HOP)
    y = y.T[:n]
    if len(y) < n:
        y = np.pad(y, ((0, n - len(y)), (0, 0)))
    return y.astype(np.float32)


def _read(f: sf.SoundFile, start: int, n: int, ch: int) -> np.ndarray:
    if start >= f.frames:
        return np.zeros((n, ch), dtype=np.float32)
    f.seek(start)
    x = f.read(n, dtype="float32", always_2d=True)
    if x.shape[1] != ch:
        x = np.repeat(x[:, :1], ch, axis=1) if x.shape[1] == 1 else x[:, :ch]
    if len(x) < n:
        x = np.pad(x, ((0, n - len(x)), (0, 0)))
    return x


def _block_key(paths: list[str], s: int, e: int, a: int, n: int, sr: int, regions: list[tuple[int, int]] | None) -> str:
    """Name of one block's cached result: the three files, the block, and only the dub lines that can reach it."""
    h = hashlib.sha1(f"{VERSION}|{s}|{e}|{a}|{n}".encode())
    for p in paths:
        st = os.stat(p)
        h.update(f"|{st.st_size}|{st.st_mtime_ns}".encode())
    if regions:
        t0, t1 = a * 1000.0 / sr, (a + n) * 1000.0 / sr
        h.update(repr([(x, y) for x, y in regions if y + LINE_PAD_MS >= t0 and x - LINE_PAD_MS <= t1]).encode())
    return h.hexdigest()[:20]


def clean_background(orig_path: str, vocals_path: str, bg_path: str, out_path: str, progress=None,
                     regions: list[tuple[int, int]] | None = None, cache_dir: str | None = None) -> dict:
    """Write a cleaned copy of `bg_path` to `out_path` (24-bit WAV, same rate, channels and length).

    Raises ValueError when the three files do not share a sample rate (the caller then keeps the raw background).
    Samples past the end of the original or voice file are copied unchanged.

    cache_dir: every ~30 s block's result is kept there, named by what it depends on (the files and the dub lines that
    reach it). When one line is made again only the blocks near it are cleaned again, not the whole video (before, each
    new voice line re-cleaned all 8 minutes of a video). The result is identical with or without the cache."""
    out = Path(out_path)
    cache = Path(cache_dir) if cache_dir else None
    used: set[str] = set()
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.stem}.{uuid.uuid4().hex[:8]}.part.wav")
    try:
        with sf.SoundFile(orig_path) as fo, sf.SoundFile(vocals_path) as fv, sf.SoundFile(bg_path) as fb:
            sr, ch, total = fb.samplerate, fb.channels, fb.frames
            if fo.samplerate != sr or fv.samplerate != sr:
                raise ValueError("original, voice and background have different sample rates")
            valid = min(total, fo.frames, fv.frames)
            before = after = 0.0
            with sf.SoundFile(str(tmp), "w", sr, ch, "PCM_24") as fw:
                for s in range(0, total, BLOCK):
                    e = min(total, s + BLOCK)
                    a = max(0, s - PAD)
                    n = min(total, e + PAD) - a
                    hit = None
                    if cache:
                        hit = cache / f"blk_{s // BLOCK:04d}_{_block_key([orig_path, vocals_path, bg_path], s, e, a, n, sr, regions)}.npz"
                        used.add(hit.name)
                    if hit is not None and hit.exists():
                        try:
                            with np.load(hit) as z:
                                y, bb, aa = z["y"], float(z["before"]), float(z["after"])
                        except Exception:  # noqa: BLE001  a broken cache file is simply made again
                            hit.unlink(missing_ok=True)
                            y = None
                        if y is not None:
                            before += bb
                            after += aa
                            fw.write(np.clip(y, -1.0, 1.0))
                            if progress:
                                progress(e / total)
                            continue
                    b = _read(fb, a, n, ch)
                    y = clean_block(_read(fo, a, n, ch), _read(fv, a, n, ch), b, sr, regions, a)
                    if valid < a + n:  # no original/voice to compare with: keep the raw background there
                        k = max(0, valid - a)
                        y[k:] = b[k:]
                    y, b = y[s - a: e - a], b[s - a: e - a]
                    bb = float(np.sum(b.astype(np.float64) ** 2))
                    aa = float(np.sum((b - y).astype(np.float64) ** 2))
                    before += bb
                    after += aa
                    y = np.clip(y, -1.0, 1.0)
                    if hit is not None:
                        tmpn = hit.with_name(f"{hit.stem}.{uuid.uuid4().hex[:6]}.tmp.npz")
                        try:
                            np.savez(tmpn, y=y, before=bb, after=aa)
                            os.replace(tmpn, hit)
                        except OSError:
                            tmpn.unlink(missing_ok=True)
                    fw.write(y)
                    if progress:
                        progress(e / total)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    if cache:  # blocks of older lines / older versions are no longer needed
        for old in cache.glob("blk_*.npz"):
            if old.name not in used:
                old.unlink(missing_ok=True)
    removed = 10 * np.log10(after / before) if before > 0 and after > 0 else -120.0
    return {"version": VERSION, "removed_db": round(float(removed), 1)}
