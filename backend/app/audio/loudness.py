"""Loudness profiles and EBU R128 measurement (ffmpeg ebur128, streamed; no whole-file loads).

Platform figures come from public pages and MUST be verified against the client's current spec before use.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    name: str
    target_lufs: float
    tol_lu: float
    true_peak_max: float  # dBTP ceiling
    dialogue_gated: bool = False
    flag_lu: float | None = None  # partner QC flags beyond this


PROFILES: dict[str, Profile] = {
    "netflix": Profile("netflix", -27.0, 2.0, -2.0, True, 3.0),
    "paramount": Profile("paramount", -24.0, 2.0, -2.0, True),
    "ebu_r128": Profile("ebu_r128", -23.0, 1.0, -1.0),
    "web": Profile("web", -16.0, 1.5, -1.5),
}


def get_profile(name: str, custom: dict | None = None) -> Profile:
    if name == "custom" and custom:
        return Profile("custom", float(custom.get("target_lufs", -16)), float(custom.get("tol_lu", 1.5)),
                       float(custom.get("true_peak_max", -1.5)), bool(custom.get("dialogue_gated", False)))
    return PROFILES.get(name, PROFILES["web"])


def measure(path: str) -> dict:
    """Integrated LUFS, LRA and true peak (dBTP) of a file. Returns -inf values for silence."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-protocol_whitelist", "file", "-loglevel", "info", "-nostats", "-i", path, "-af", "ebur128=peak=true", "-f", "null", "-"]
    import subprocess

    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=3600)
    return parse(p.stderr)


def parse(txt: str) -> dict:
    """Read the ebur128 summary ffmpeg prints at the end (last occurrences win)."""
    def last(pat):
        m = re.findall(pat, txt)
        return float(m[-1]) if m else float("-inf")

    i = last(r"I:\s+(-?[\d.]+|-inf)\s+LUFS")
    lra = last(r"LRA:\s+(-?[\d.]+)\s+LU")
    tp = last(r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS")
    return {"lufs": i, "lra": lra if lra != float("-inf") else 0.0, "true_peak": tp}
