"""A local, offline guess of who is speaking, from the voice pitch alone.

Used only when the AI helper cannot judge a speaker (no credit, network down, bad answer), so voice casting never has to
guess blindly. Typical speaking pitch (median fundamental frequency): grown men 85-155 Hz, grown women 165-255 Hz,
children above about 245 Hz. The ranges overlap a little, so this is a fallback and not the first choice.
"""
from __future__ import annotations

import numpy as np
import soundfile as sf

RATE = 16000
FRAME = 640  # 40 ms
HOP = 160  # 10 ms
F_MIN, F_MAX = 70.0, 500.0


def median_pitch(path: str, max_s: float = 30.0) -> float | None:
    """Median pitch in Hz over the clearly voiced frames of a recording, or None when there is no clear voice."""
    try:
        x, sr = sf.read(path, dtype="float32", always_2d=True)
    except Exception:  # noqa: BLE001  unreadable audio: no estimate
        return None
    x = x.mean(axis=1)
    if sr != RATE:
        import soxr

        x = soxr.resample(x, sr, RATE, quality="HQ")
    x = x[: int(max_s * RATE)]
    if len(x) < FRAME * 3:
        return None
    loud = float(np.sqrt((x ** 2).mean()))
    if loud < 1e-4:
        return None
    lo, hi = int(RATE / F_MAX), int(RATE / F_MIN)
    win = np.hanning(FRAME).astype(np.float32)
    f0s: list[float] = []
    for a in range(0, len(x) - FRAME, HOP * 2):
        fr = x[a: a + FRAME]
        if float(np.sqrt((fr ** 2).mean())) < loud * 0.5:  # skip quiet frames: pauses and breaths
            continue
        fr = (fr - fr.mean()) * win
        spec = np.fft.rfft(fr, 2 * FRAME)
        ac = np.fft.irfft(spec * np.conj(spec))[: FRAME]
        if ac[0] <= 0:
            continue
        ac = ac / ac[0]
        seg = ac[lo: min(hi, FRAME - 1)]
        if len(seg) == 0:
            continue
        k = int(seg.argmax())
        if seg[k] < 0.55:  # not clearly voiced (noise, a consonant)
            continue
        # a half-length peak means the real period is the shorter one: an octave error otherwise
        lag = lo + k
        half = lag // 2
        if half >= lo and ac[half] > 0.9 * ac[lag]:
            lag = half
        f0s.append(RATE / lag)
    if len(f0s) < 8:
        return None
    return float(np.median(f0s))


def profile_from_pitch(f0: float | None) -> tuple[str, str]:
    """(gender, age) guessed from the pitch. A child's gender cannot be told from pitch, so it is left empty."""
    if f0 is None:
        return "", ""
    if f0 >= 245:
        return "", "child"
    if f0 >= 205:
        return "female", "young"
    if f0 >= 165:
        return "female", "adult"
    return "male", "adult"
