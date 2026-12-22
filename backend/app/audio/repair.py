"""Safe automatic repairs for generated voice takes (local, free). Applied at mix time to a copy; stored takes never change.

* declip: a voice service sometimes returns a take whose loudest syllables are flattened at full scale (heard as a
  crackle on shouts). Short flattened runs are redrawn from the samples around them (cubic), the way a restoration
  tool does it. Long runs are left alone (they need a new take) and are reported by the QC instead.
* edge fades: a take that starts or ends in the middle of a sound clicks where it is placed. Every take gets a
  2 ms fade in and an 8 ms fade out, far too short to hear as a fade.
"""
from __future__ import annotations

import numpy as np
from scipy.interpolate import CubicSpline

from app.core.timebase import SR

CLIP_LEVEL = 0.99  # a sample at or above this (absolute) is taken as flattened
MIN_RUN = 2  # samples; a single sample at full scale is just a peak
MAX_REPAIR_RUN = SR // 1000  # 1 ms (48 samples): longer runs cannot be redrawn reliably
CONTEXT = 8  # good samples used on each side
FADE_IN_MS, FADE_OUT_MS = 2, 8


def clipped_runs(m: np.ndarray, level: float = CLIP_LEVEL, min_run: int = MIN_RUN) -> list[tuple[int, int]]:
    """[start, end) runs of samples at or above `level` (absolute), at least `min_run` long. `m` is mono."""
    a = np.abs(m) >= level
    if not a.any():
        return []
    d = np.diff(np.concatenate([[0], a.astype(np.int8), [0]]))
    s, e = np.where(d == 1)[0], np.where(d == -1)[0]
    return [(int(x), int(y)) for x, y in zip(s, e) if y - x >= min_run]


def declip(x: np.ndarray) -> tuple[np.ndarray, int, int]:
    """Redraw short flattened runs. Returns (copy, runs repaired, runs too long to repair). (n, ch) or (n,) float32."""
    y = np.array(x, dtype=np.float32, copy=True)
    two = y.ndim == 2
    chans = range(y.shape[1]) if two else [None]
    fixed = left = 0
    for ch in chans:
        m = y[:, ch] if two else y
        for s, e in clipped_runs(m):
            if e - s > MAX_REPAIR_RUN or s < CONTEXT or e + CONTEXT > len(m):
                left += 1
                continue
            idx = np.r_[s - CONTEXT: s, e: e + CONTEXT]
            sp = CubicSpline(idx, m[idx].astype(np.float64))
            new = sp(np.arange(s, e))
            sign = np.sign(m[s:e].mean())
            # the true wave went beyond the flat top: keep the redraw on the far side of it, never inside
            m[s:e] = np.where(sign * new > np.abs(m[s:e]), new, m[s:e]).astype(np.float32)
            fixed += 1
    return y, fixed, left


def edge_fades(x: np.ndarray, in_ms: float = FADE_IN_MS, out_ms: float = FADE_OUT_MS) -> np.ndarray:
    """Very short fades at both ends (in place on a copy). (n, ch) float32."""
    y = np.array(x, dtype=np.float32, copy=True)
    n_in, n_out = min(len(y), int(SR * in_ms / 1000)), min(len(y), int(SR * out_ms / 1000))
    shape = (-1, 1) if y.ndim == 2 else (-1,)
    if n_in:
        y[:n_in] *= np.linspace(0, 1, n_in, dtype=np.float32).reshape(shape)
    if n_out:
        y[-n_out:] *= np.linspace(1, 0, n_out, dtype=np.float32).reshape(shape)
    return y


def hot_start(x: np.ndarray, edge_db: float = 24.0) -> bool:
    """The take's first 5 ms are within `edge_db` of its loudest 20 ms: it starts in the middle of a sound."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    n, w = SR * 5 // 1000, SR // 50
    if len(m) < SR // 10:
        return False
    head = float(np.mean(m[:n].astype(np.float64) ** 2))
    k = len(m) // w
    top = float((m[: k * w].reshape(k, w).astype(np.float64) ** 2).mean(axis=1).max())
    return head > top * 10 ** (-edge_db / 10)


def take(x: np.ndarray) -> np.ndarray:
    """Every safe repair, in order. A take that already starts quietly keeps its first samples exactly (the fade in is
    only for a take that starts in the middle of a sound); every take gets the short fade out."""
    y, _, _ = declip(x)
    return edge_fades(y, FADE_IN_MS if hot_start(y) else 0, FADE_OUT_MS)
