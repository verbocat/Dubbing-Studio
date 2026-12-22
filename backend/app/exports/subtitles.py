"""Cue builder (chars/line, lines/cue, reading speed) and SRT / VTT writers. Delivery tags never appear."""
from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass

from app.core.text import strip_tags
from app.core.timebase import tc
from app.services.languages import Language, get_language


@dataclass
class Cue:
    start_ms: int
    end_ms: int
    text: str
    segment_id: str | None = None


_SOFT_BREAK = "。！？，、；：,.!?;: ฯ"  # places a line may break in text with no spaces


def _wrap(text: str, width: int, max_lines: int, spaces: bool = True) -> list[str]:
    if spaces:
        return textwrap.wrap(text, width=width, break_long_words=False, break_on_hyphens=False) or [text]
    return _chunks(text, width)


def _chunks(text: str, width: int) -> list[str]:
    """Chinese, Japanese, Thai...: no spaces between words, so break by character, after punctuation where possible."""
    out, rest = [], text.strip()
    while len(rest) > width:
        cut = max((i + 1 for i, ch in enumerate(rest[:width]) if ch in _SOFT_BREAK), default=0)
        if cut < width // 2:
            cut = width
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        out.append(rest)
    return out or [text]


def build_cues(items: list[tuple[int, int, str, str | None]], lang: str, min_ms: int = 800, max_ms: int = 7000) -> list[Cue]:
    """items: (start_ms, end_ms, text, segment_id). Splits cues that exceed lines/cue or reading speed."""
    L: Language = get_language(lang)
    cues: list[Cue] = []
    for s, e, raw, sid in items:
        text = re.sub(r"\s+", " ", strip_tags(raw)).strip()
        if not text:
            continue
        cap = L.max_cpl * L.max_lines
        if len(text) <= cap:
            parts = [text]
        else:  # split on sentence/clause boundaries into <= cap chunks
            chunks = re.split(r"(?<=[.!?।,;؟،])\s+|(?<=[。！？，、；])", text)
            parts, cur = [], ""
            for ch in chunks:
                if cur and len(cur) + 1 + len(ch) > cap:
                    parts.append(cur)
                    cur = ch
                else:
                    cur = (cur + (" " if L.spaces else "") + ch).strip()
            if cur:
                parts.append(cur)
            parts = [q for p in parts for q in (_wrap(p, cap, 1, L.spaces) or [p])]
        total = sum(len(p) for p in parts) or 1
        t = s
        for i, p in enumerate(parts):
            share = (e - s) * len(p) / total
            end = e if i == len(parts) - 1 else int(t + share)
            # reading speed: extend the end into silence is the caller's job; here only enforce a minimum
            end = max(end, min(t + min_ms, e if e - t >= min_ms else t + min_ms))
            lines = _wrap(p, L.max_cpl, L.max_lines, L.spaces)
            cues.append(Cue(int(t), int(min(end, max(e, t + 1))), "\n".join(lines), sid))
            t = end
    # no overlaps between consecutive cues
    cues.sort(key=lambda c: c.start_ms)
    for a, b in zip(cues, cues[1:]):
        if a.end_ms > b.start_ms:
            a.end_ms = max(a.start_ms + 1, b.start_ms)
    return cues


def reading_issues(cues: list[Cue], lang: str) -> list[tuple[Cue, str]]:
    L = get_language(lang)
    out = []
    for c in cues:
        dur = max(0.001, (c.end_ms - c.start_ms) / 1000)
        if len(c.text.replace("\n", "")) / dur > L.max_cps_read * 1.25:
            out.append((c, "reading speed too high"))
        if any(len(x) > L.max_cpl for x in c.text.split("\n")) or c.text.count("\n") + 1 > L.max_lines:
            out.append((c, "line too long"))
    return out


def to_srt(cues: list[Cue]) -> str:
    return "\n".join(f"{i}\n{tc(c.start_ms)} --> {tc(c.end_ms)}\n{c.text}\n" for i, c in enumerate(cues, 1))


def to_vtt(cues: list[Cue]) -> str:
    body = "\n".join(f"{tc(c.start_ms, '.')} --> {tc(c.end_ms, '.')}\n{c.text}\n" for c in cues)
    return "WEBVTT\n\n" + body
