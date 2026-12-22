"""Where the actor pauses, the dub voice pauses too.

Why: when an actor stops mid-line ("It's your meeting. ... Why don't you start talking"), the dub voice used to say
the whole translation in one breath. The lip-sync placement (app/audio/phrase_align.py) can only move the dub's parts
to the original's phrases when the dub clip HAS a break at about the same place, and measured on real takes a comma
in the text gives the voice no break in about half the lines (Breaking Bad, Subandi: 2026-12-21). So the text that is
SENT to the voice gets an ellipsis at the word boundary that matches each long pause of the original (by how much of
the line has been said, counted in syllables, snapped to punctuation the translation already has). The ellipsis is the
pause mark the voice service documents for its tag models; the line's own text, subtitles and script never change.

Works for any language: word boundaries are spaces; scripts written without spaces (Chinese, Japanese, Thai ...) only
use punctuation the translation already has.
"""
from __future__ import annotations

import re

from app.core.syllables import count as syllables
from app.core.text import strip_tags

PAUSE_MS = 550        # a silence between two words of the original at least this long gets a pause in the dub
MAX_SHIFT = 0.2       # the dub boundary may sit at most this far (fraction of the line) from where the pause is
BARE_PAUSE_MS = 1000  # a boundary WITHOUT punctuation is used only for a pause this long ...
BARE_SHIFT = 0.12     # ... that sits this close to it, ...
BARE_SYL = 2          # ... between two words of at least this many syllables (never "तुम... हो", "रॉकेट... की")
MAX_MARKS = 2         # more pause marks than this make a line sound halting
MARK = "..."
_END = re.compile(r"[.?!。？！।॥؟…]+$")     # a sentence end: the voice already stops there
_SOFT = re.compile(r"[,;:，、；：—–-]+$")   # a comma-like mark: often no audible break, so it is made a pause
_TAG = re.compile(r"^\[[^\]]{1,40}\]$")


def long_pauses(words: list[dict], min_ms: int = PAUSE_MS) -> list[tuple[int, int]]:
    """(index of the word before the pause, pause length ms) for each long pause between the words of a line."""
    ws = [w for w in words or [] if isinstance(w, dict) and "start_ms" in w and "end_ms" in w]
    ws.sort(key=lambda w: w["start_ms"])
    return [(i, int(ws[i + 1]["start_ms"]) - int(ws[i]["end_ms"])) for i in range(len(ws) - 1)
            if int(ws[i + 1]["start_ms"]) - int(ws[i]["end_ms"]) >= min_ms]


def mark_pauses(translation: str, words: list[dict], src_lang: str = "", dst_lang: str = "", min_ms: int = PAUSE_MS) -> str:
    """The translation with a pause mark where the original speaker pauses; unchanged when nothing fits."""
    text = translation or ""
    ws = sorted((w for w in words or [] if isinstance(w, dict) and "start_ms" in w and "end_ms" in w), key=lambda w: w["start_ms"])
    pauses = long_pauses(ws, min_ms)
    if not pauses or not strip_tags(text):
        return text
    # how far through the original line each pause comes, in syllables said
    syl = [max(syllables(str(w.get("text", "")), src_lang), 0.5) for w in ws]
    total = sum(syl)
    wanted = [(sum(syl[:i + 1]) / total, ms) for i, ms in pauses]
    toks = text.split(" ")
    spaced = len([t for t in toks if t.strip()]) > 1
    # candidate boundaries in the dub: after token k (spaced scripts), or after punctuation (unspaced scripts)
    cands: list[tuple[float, int, int]] = []  # (fraction said, token index, char index inside the token or -1)
    dsyl = [0.0 if _TAG.match(t.strip()) else syllables(t, dst_lang) for t in toks]
    dtotal = sum(dsyl) or 1.0
    if spaced:
        acc = 0.0
        for k, t in enumerate(toks[:-1]):
            acc += dsyl[k]
            if t.strip() and not _TAG.match(t.strip()):
                cands.append((acc / dtotal, k, -1))
    else:
        flat = text
        for m in re.finditer(r"[,;:，、；：。？！?!.…]+", flat):
            if m.end() < len(flat.rstrip()):
                cands.append((syllables(flat[:m.end()], dst_lang) / dtotal, 0, m.end()))
    if not cands:
        return text
    used: set[int] = set()
    picks: list[tuple[int, int]] = []
    bare_used = False
    for f, ms in sorted(wanted, key=lambda x: -x[1])[:MAX_MARKS * 2]:  # the longest pauses matter most to the eye
        best, score = None, None
        for n, (g, k, ci) in enumerate(cands):
            if n in used:
                continue
            d = abs(g - f)
            if d > MAX_SHIFT:
                continue
            tok = toks[k] if ci < 0 else text[:ci]
            punct = bool(_END.search(tok.rstrip()) or _SOFT.search(tok.rstrip()))
            if not punct:
                # a bare word boundary: only for a very long pause, close by, between two full words, once per line
                nxt = toks[k + 1] if k + 1 < len(toks) else ""
                if (bare_used or ms < BARE_PAUSE_MS or d > BARE_SHIFT or dsyl[k] < BARE_SYL
                        or syllables(nxt, dst_lang) < BARE_SYL or _TAG.match(nxt.strip() or "x")):
                    continue
            sc = d - (0.08 if punct else 0.0)
            if score is None or sc < score:
                best, score = n, sc
        if best is not None:
            g, k, ci = cands[best]
            tok = toks[k] if ci < 0 else text[:ci]
            if not (_END.search(tok.rstrip()) or _SOFT.search(tok.rstrip())):
                bare_used = True
            used.add(best)
            picks.append((k, ci))
            if len(picks) >= MAX_MARKS:
                break
    if not picks:
        return text
    if spaced:
        out = list(toks)
        for k, _ in picks:
            out[k] = _with_mark(out[k])
        return " ".join(out)
    out_s, prev = [], 0
    for _, ci in sorted(picks, key=lambda x: x[1]):
        out_s.append(_with_mark(text[prev:ci]))
        prev = ci
    out_s.append(text[prev:])
    return "".join(out_s)


def _with_mark(tok: str) -> str:
    """A pause after this token: a sentence end is a pause already; a comma-like mark becomes the pause mark."""
    t = tok.rstrip()
    tail = tok[len(t):]
    if not t or _END.search(t):
        return tok
    m = _SOFT.search(t)
    if m:
        t = t[:m.start()]
    return t + MARK + tail


def spoken_text(seg, src_lang: str = "", dst_lang: str = "") -> str:
    """The text the voice is asked to say for a line: its translation plus pause marks (dialogue only)."""
    text = seg.translation or ""
    if getattr(seg, "kind", "dialogue") != "dialogue" or not seg.words:
        return text
    try:
        return mark_pauses(text, seg.words, src_lang, dst_lang)
    except Exception:  # noqa: BLE001  a pause mark is a nicety: the plain line is always fine
        return text
