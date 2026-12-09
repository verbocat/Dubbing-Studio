"""Timing fit: estimates (text stage) and the audio-stage fit-check decision. Pure logic."""
from __future__ import annotations

from dataclasses import dataclass

from app.core.text import strip_tags

TEMPO_TTS_CAP = 1.25  # TTS-native speaking rate
TEMPO_FX_CAP = 1.15  # gentle post-tempo
GREEN = 0.05


def estimate_ms(text: str, cps: float) -> int:
    n = len(strip_tags(text).replace(" ", "")) if False else len(strip_tags(text))
    return int(n / max(cps, 1.0) * 1000)


def budget_chars(slot_ms: int, cps: float) -> int:
    return max(1, int(slot_ms / 1000 * cps))


def band(est_ms: int, slot_ms: int, max_speedup: float = TEMPO_TTS_CAP * TEMPO_FX_CAP) -> str:
    """green: within ~5 %; amber: fits with an allowed speed-up; red: beyond."""
    if slot_ms <= 0:
        return "red"
    if est_ms <= slot_ms * (1 + GREEN):
        return "green"
    return "amber" if est_ms <= slot_ms * max_speedup else "red"


@dataclass
class FitDecision:
    action: str  # ok | rate | tempo | borrow | shorten | review
    rate: float = 1.0
    tempo: float = 1.0
    borrow_ms: int = 0
    overrun_ms: int = 0


def decide(measured_ms: int, slot_ms: int, gap_after_ms: int, *, supports_rate: bool, rate_done: bool = False,
           tempo_done: bool = False, allow_borrow: bool = True, shortens_left: int = 3) -> FitDecision:
    """Ordered ladder from the spec. Each stage is applied, then the clip is measured again:
    native rate (cap 1.25) -> gentle tempo (cap 1.15) -> borrow silence from the gap -> shorten + regenerate -> needs review."""
    over = measured_ms - slot_ms
    if over <= slot_ms * 0.01:
        return FitDecision("ok")
    ratio = measured_ms / max(slot_ms, 1)
    if supports_rate and not rate_done:
        return FitDecision("rate", rate=round(min(ratio + 0.01, TEMPO_TTS_CAP), 3))
    if not tempo_done:
        return FitDecision("tempo", tempo=round(min(ratio + 0.005, TEMPO_FX_CAP), 3))
    if allow_borrow and over <= gap_after_ms:
        return FitDecision("borrow", borrow_ms=over)
    if shortens_left > 0:
        return FitDecision("shorten", overrun_ms=over)
    return FitDecision("review", overrun_ms=over)
