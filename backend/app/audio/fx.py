"""Instant voice tweaks: pitch, tempo, bass and treble on a finished clip. No new voice generation is needed.

The browser asks for a tweaked copy while the user drags a slider, and the mix step builds the very same copy,
so what is heard in the editor is what is exported. Volume (gain) is not here: it is a plain multiplication that
both the player and the mixer do themselves.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from app.audio import ff

LIMITS = {"pitch": (-6.0, 6.0), "tempo": (0.7, 1.5), "bass": (-12.0, 12.0), "treble": (-12.0, 12.0)}
NEUTRAL = {"pitch": 0.0, "tempo": 1.0, "bass": 0.0, "treble": 0.0}


def clean(raw: dict | None) -> dict:
    """Keep only known keys, clamp to the allowed range, round, and drop values that change nothing."""
    out: dict[str, float] = {}
    for k, (lo, hi) in LIMITS.items():
        if raw and raw.get(k) is not None:
            try:
                v = float(raw[k])
            except (TypeError, ValueError):
                continue
            if v != v:  # NaN
                continue
            v = round(min(hi, max(lo, v)), 2)
            if abs(v - NEUTRAL[k]) > 1e-9:
                out[k] = v
    return out


def key(fx: dict | None) -> str:
    c = clean(fx)
    return hashlib.sha1(json.dumps(c, sort_keys=True).encode()).hexdigest()[:10] if c else ""


def filters(fx: dict) -> str:
    c = clean(fx)
    chain = []
    if "pitch" in c or "tempo" in c:
        chain.append(f"rubberband=tempo={c.get('tempo', 1.0):.4f}:pitch={2 ** (c.get('pitch', 0.0) / 12):.6f}")
    if "bass" in c:
        chain.append(f"bass=g={c['bass']}:f=200")
    if "treble" in c:
        chain.append(f"treble=g={c['treble']}:f=3500")
    return ",".join(chain)


def render(src: str | Path, dst: str | Path, fx: dict) -> None:
    """Write a tweaked copy of src. Atomic, so a clip that is being fetched is never half written."""
    chain = filters(fx)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{os.getpid()}_{time.time_ns()}_{dst.name}")
    try:
        ff.ffmpeg(["-i", str(src), "-af", chain, "-c:a", "pcm_s16le", "-f", "wav", str(tmp)], timeout=60)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def forget_old(folder: str | Path, prefix: str, max_age_s: int = 900) -> None:
    """Tweaked copies are a cache: drop this line's copies that nobody has asked for lately."""
    now = time.time()
    for f in Path(folder).glob(f"{prefix}*"):
        try:
            if now - f.stat().st_mtime > max_age_s:
                f.unlink()
        except OSError:
            pass
