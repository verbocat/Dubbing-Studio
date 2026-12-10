"""Step 6: words -> segments. Pure functions, all thresholds configurable."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.connectors.base import Word

SENT_END = (".", "?", "!", "।", "…", "。")


@dataclass
class SegConfig:
    pause_ms: int = 700
    min_ms: int = 1200
    max_ms: int = 10_000
    tiny_ms: int = 500
    min_gap_ms: int = 10
    overlap_gap_ms: int = 300  # speaker switch under this gap is a suspect overlap
    merge_gap_ms: int = 2000  # same speaker, nobody else in between, pause under this: keep it as one segment


@dataclass
class SegDraft:
    start_ms: int
    end_ms: int
    speaker: str
    words: list[Word] = field(default_factory=list)
    suspect: bool = False

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words).strip()


def _mk(words: list[Word]) -> SegDraft:
    return SegDraft(words[0].start_ms, words[-1].end_ms, words[0].speaker, list(words))


def _split_long(seg: SegDraft, cfg: SegConfig) -> list[SegDraft]:
    if seg.end_ms - seg.start_ms <= cfg.max_ms or len(seg.words) < 2:
        return [seg]
    ws = seg.words
    mid = seg.start_ms + (seg.end_ms - seg.start_ms) // 2
    best, score = None, None
    for i in range(1, len(ws)):
        gap = ws[i].start_ms - ws[i - 1].end_ms
        sentence = ws[i - 1].text.endswith(SENT_END)
        dist = abs(ws[i].start_ms - mid)
        sc = (0 if sentence else 1, -gap, dist)  # prefer sentence ends, then biggest pause, then nearest the middle
        if score is None or sc < score:
            best, score = i, sc
    a, b = _mk(ws[:best]), _mk(ws[best:])
    return _split_long(a, cfg) + _split_long(b, cfg)


def segment(words: list[Word], cfg: SegConfig | None = None) -> list[SegDraft]:
    cfg = cfg or SegConfig()
    words = sorted((w for w in words if w.text.strip()), key=lambda w: (w.start_ms, w.end_ms))
    segs: list[SegDraft] = []
    cur: list[Word] = []

    def flush():
        nonlocal cur
        if cur:
            segs.append(_mk(cur))
        cur = []

    for w in words:
        if cur:
            gap = w.start_ms - cur[-1].end_ms
            dur = cur[-1].end_ms - cur[0].start_ms
            if (w.speaker != cur[-1].speaker or gap >= cfg.pause_ms
                    or (cur[-1].text.endswith(SENT_END) and dur >= cfg.min_ms)):
                flush()
        cur.append(w)
    flush()

    # hard max
    out: list[SegDraft] = []
    for s in segs:
        out += _split_long(s, cfg)

    # merge tiny segments into a same-speaker neighbour
    merged: list[SegDraft] = []
    for s in out:
        if merged and (s.end_ms - s.start_ms) < cfg.tiny_ms and merged[-1].speaker == s.speaker \
                and s.start_ms - merged[-1].end_ms < cfg.pause_ms * 2 \
                and (s.end_ms - merged[-1].start_ms) <= cfg.max_ms:
            merged[-1] = _mk(merged[-1].words + s.words)
        else:
            merged.append(s)
    # a tiny first segment merges forward
    if len(merged) > 1 and (merged[0].end_ms - merged[0].start_ms) < cfg.tiny_ms and merged[0].speaker == merged[1].speaker \
            and merged[1].end_ms - merged[0].start_ms <= cfg.max_ms:
        merged[1] = _mk(merged[0].words + merged[1].words)
        merged.pop(0)

    # one speaker talking on until somebody else speaks is one segment (as long as it still fits the max length)
    joined: list[SegDraft] = []
    for s in sorted(merged, key=lambda x: (x.start_ms, x.end_ms)):
        last = joined[-1] if joined else None
        if last and last.speaker == s.speaker and 0 <= s.start_ms - last.end_ms <= cfg.merge_gap_ms \
                and s.end_ms - last.start_ms <= cfg.max_ms:
            joined[-1] = _mk(last.words + s.words)
        else:
            joined.append(s)
    merged = joined

    # same-speaker min gap; different-speaker overlap suspicion
    by_spk: dict[str, SegDraft] = {}
    for s in sorted(merged, key=lambda x: (x.start_ms, x.end_ms)):
        prev = by_spk.get(s.speaker)
        if prev and s.start_ms < prev.end_ms + cfg.min_gap_ms:
            prev.end_ms = max(prev.start_ms + 1, s.start_ms - cfg.min_gap_ms)
        by_spk[s.speaker] = s
    ordered = sorted(merged, key=lambda x: (x.start_ms, x.end_ms))
    for a, b in zip(ordered, ordered[1:]):
        if a.speaker != b.speaker and b.start_ms - a.end_ms < cfg.overlap_gap_ms:
            a.suspect = b.suspect = True
    for s in ordered:
        if any(w.confidence < 0.6 for w in s.words):
            s.suspect = True
    return ordered
