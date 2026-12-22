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


def voice_features(path: str, max_s: float = 40.0) -> dict:
    """What can be measured of a voice, without any AI: median pitch (Hz), how much the pitch moves (semitones, a flat reader
    against a lively actor), brightness (spectral centroid of the voiced frames, Hz: a deep, dark voice is low) and noisiness
    (spectral flatness of the voiced frames, 0-1: rough, breathy or gravelly voices are higher). {} when there is no clear voice."""
    try:
        x, sr = sf.read(path, dtype="float32", always_2d=True)
    except Exception:  # noqa: BLE001
        return {}
    x = x.mean(axis=1)
    if sr != RATE:
        import soxr

        x = soxr.resample(x, sr, RATE, quality="HQ")
    x = x[: int(max_s * RATE)]
    if len(x) < FRAME * 3:
        return {}
    loud = float(np.sqrt((x ** 2).mean()))
    if loud < 1e-4:
        return {}
    lo, hi = int(RATE / F_MAX), int(RATE / F_MIN)
    win = np.hanning(FRAME).astype(np.float32)
    freqs = np.fft.rfftfreq(FRAME, 1 / RATE)
    band = (freqs >= 80) & (freqs <= 6000)
    f0s, cents, flats = [], [], []
    for a in range(0, len(x) - FRAME, HOP * 2):
        fr = x[a: a + FRAME]
        if float(np.sqrt((fr ** 2).mean())) < loud * 0.5:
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
        if seg[k] < 0.55:
            continue
        lag = lo + k
        half = lag // 2
        if half >= lo and ac[half] > 0.9 * ac[lag]:
            lag = half
        f0s.append(RATE / lag)
        mag = np.abs(np.fft.rfft(fr))[band] + 1e-9
        f = freqs[band]
        cents.append(float((f * mag).sum() / mag.sum()))
        flats.append(float(np.exp(np.log(mag).mean()) / mag.mean()))
    if len(f0s) < 8:
        return {}
    semis = 12 * np.log2(np.array(f0s) / np.median(f0s))
    q75, q25 = np.percentile(semis, [75, 25])
    # base pitch: the low end of the voice (20th percentile). Shouting and excitement push the median up a lot (Breaking Bad:
    # a man at 130 Hz calm measured 230 Hz overall) while the low end stays near the speaker's natural voice, which is what a
    # calm sample clip of a library voice shows. voiced_s: how much clear voice was measured (below ~2.5 s the numbers are weak).
    return {"pitch_hz": round(float(np.median(f0s)), 1), "pitch_range_st": round(float(q75 - q25), 2),
            "brightness_hz": round(float(np.median(cents)), 0), "noisiness": round(float(np.median(flats)), 4),
            "base_pitch_hz": round(float(np.percentile(f0s, 20)), 1), "voiced_s": round(len(f0s) * HOP * 2 / RATE, 2)}
