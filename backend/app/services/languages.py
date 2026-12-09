"""Language registry: adding a language is configuration only."""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Language:
    code: str
    name: str
    script: str
    cps: float  # speaking rate, characters per second (default; recalibrated per voice from real clips)
    max_cpl: int  # subtitle characters per line
    max_lines: int = 2
    max_cps_read: float = 17.0  # subtitle reading speed
    rtl: bool = False


LANGUAGES: dict[str, Language] = {
    l.code: l
    for l in [
        Language("en", "English", "Latin", 15.0, 42),
        Language("hi", "Hindi", "Devanagari", 13.0, 34, 2, 13.0),
    ]
}


def get_language(code: str) -> Language:
    base = (code or "en").split("-")[0].lower()
    return LANGUAGES.get(base) or Language(base, base, "Latin", 14.0, 40)


def registry() -> list[dict]:
    return [asdict(l) for l in LANGUAGES.values()]
