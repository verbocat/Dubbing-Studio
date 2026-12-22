"""Text helpers: delivery-tag stripping, sanitising pasted text, word diff."""
from __future__ import annotations

import difflib
import re
import unicodedata

TAG_RE = re.compile(r"\[[^\[\]\n]{1,40}\]")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f‎‏‪-‮⁦-⁩]")
HTML_RE = re.compile(r"<[^>]{0,200}>")
NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")
ALLOWED_TAG = re.compile(r"^\[[a-zA-Z][a-zA-Z \-]{0,30}\]$")


def strip_tags(text: str) -> str:
    """Delivery tags never reach subtitles, scripts or duration estimates."""
    return re.sub(r"\s{2,}", " ", TAG_RE.sub("", text or "")).strip()


def sanitize(text: str) -> str:
    t = HTML_RE.sub("", text or "")
    t = CTRL_RE.sub("", t)
    t = unicodedata.normalize("NFC", t)
    t = re.sub(r"[ \t ]+", " ", t)
    t = re.sub(r"\s*\n\s*", " ", t)
    return t.strip()


def validate_tags(text: str) -> list[str]:
    """Return the list of malformed bracket groups in `text` (provider tags must look like [laughs])."""
    bad = []
    for m in re.finditer(r"\[[^\]]*\]?", text):
        if not ALLOWED_TAG.match(m.group(0)):
            bad.append(m.group(0))
    return bad


def numbers(text: str) -> list[str]:
    """Numbers in the text, with digits of any script read as 0-9 (Hindi १२, Arabic ١٢, ...), so a translation that
    writes a number in its own digits still matches the original."""
    return ["".join(str(unicodedata.digit(ch, ch)) if ch.isdigit() else ch for ch in n) for n in NUM_RE.findall(text or "")]


def glossary_pairs(glossary: list | None) -> list[tuple[str, str]]:
    """(source term, translation) pairs. The new-project form sends {source, target}; older data used {src, dst}."""
    out = []
    for g in glossary or []:
        if isinstance(g, dict):
            s = str(g.get("src") or g.get("source") or "").strip()
            d = str(g.get("dst") or g.get("target") or "").strip()
            if s and d:
                out.append((s, d))
    return out


def word_diff(old: str, new: str) -> list[dict]:
    a, b = (old or "").split(), (new or "").split()
    out: list[dict] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            out.append({"op": "equal", "text": " ".join(a[i1:i2])})
        else:
            if i2 > i1:
                out.append({"op": "delete", "text": " ".join(a[i1:i2])})
            if j2 > j1:
                out.append({"op": "insert", "text": " ".join(b[j1:j2])})
    return out
