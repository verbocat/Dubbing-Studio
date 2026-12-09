"""Integer-millisecond timebase helpers. Public API exposes float seconds."""
SR = 48000


def ms_to_s(ms: int) -> float:
    return round(ms / 1000.0, 3)


def s_to_ms(s: float) -> int:
    return int(round(float(s) * 1000))


def ms_to_samples(ms: int, sr: int = SR) -> int:
    return int(round(ms * sr / 1000))


def tc(ms: int, sep: str = ",") -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{milli:03d}"
