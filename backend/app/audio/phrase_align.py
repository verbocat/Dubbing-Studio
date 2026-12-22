"""Lip-sync placement of a dubbed line inside its slot. Pure numpy; the tempo change is passed in (ffmpeg atempo).

Why: a dub line used to be placed as one block at the line start. When the actor pauses inside the line (common in
drama: "You got balls... I'll give you that... All right..."), the dub said everything in one breath, ended halfway
through the slot and left the mouth moving in silence. When a line came out short for any other reason it also ended
early. Here the dub clip is cut at its own natural breaks (the voice pauses at commas and full stops) and each part
starts when the matching phrase starts in the original. A part that is clearly shorter than its phrase is slowed a
little (never below MIN_TEMPO, so it still sounds natural). Nothing is ever sped up or cut here: the fit step before
this one handles lines that are too long.
"""
from __future__ import annotations

from typing import Callable

import numpy as np

SR = 48000
FRAME_MS = 10
ORIG_PAUSE_MS = 400   # a silence between two words of the original at least this long is a pause the dub should keep
DUB_GAP_MS = 120      # a silence inside the dub clip at least this long is a natural break where it can be cut
MIN_TEMPO = 0.86      # slow a part by at most ~14 %: slower than that sounds dragged
SHORT = 0.85          # a part shorter than 85 % of its phrase is slowed (towards 95 % of the phrase)
MAX_SHIFT = 0.35      # a dub break is only matched to a pause at about the same place in the line (fraction of length)
PAD_MS = 30
SYNC_MS = 500         # the goal: the dub starts and ends within 0.5 s of the original speech
AIM_MS = 350          # what we aim for, leaving room for measuring error
LATE_START_MS = 300   # a line may start at most this much after the mouth does, to end closer to the original end


def phrases(words: list[dict], seg_start_ms: int, slot_ms: int, min_pause_ms: int = ORIG_PAUSE_MS) -> list[tuple[int, int]]:
    """The original's spoken phrases as (start, end) in ms from the line start, split at pauses."""
    ws = sorted((w for w in words or [] if isinstance(w, dict) and "start_ms" in w and "end_ms" in w), key=lambda w: w["start_ms"])
    out: list[list[int]] = []
    for w in ws:
        a = max(0, min(slot_ms, int(w["start_ms"]) - seg_start_ms))
        b = max(a, min(slot_ms, int(w["end_ms"]) - seg_start_ms))
        if out and a - out[-1][1] < min_pause_ms:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out if b > a]


def gaps(x: np.ndarray, sr: int = SR, min_ms: int = DUB_GAP_MS) -> list[tuple[int, int]]:
    """Silences inside a clip as (start_ms, length_ms); none at the very start or end."""
    m = np.abs(x).max(axis=1) if x.ndim == 2 else np.abs(x)
    hop = int(sr * FRAME_MS / 1000)
    n = len(m) // hop
    if n < 3:
        return []
    e = np.sqrt((m[:n * hop].reshape(n, hop).astype(np.float64) ** 2).mean(axis=1) + 1e-12)
    db = 20 * np.log10(e)
    loud = db > max(np.percentile(db, 95) - 30.0, -60.0)
    out, i = [], 0
    while i < n:
        if loud[i]:
            i += 1
            continue
        j = i
        while j < n and not loud[j]:
            j += 1
        if i > 0 and j < n and (j - i) * FRAME_MS >= min_ms:
            out.append((i * FRAME_MS, (j - i) * FRAME_MS))
        i = j
    return out


def _match(orig: list[tuple[int, int]], dub_gaps: list[tuple[int, int]], dub_ms: int) -> list[tuple[int, int]]:
    """Pair original pauses with dub breaks at about the same place, in order. Returns (pause index, gap index) pairs."""
    if len(orig) < 2 or not dub_gaps:
        return []
    span0, span1 = orig[0][0], orig[-1][1]
    span = max(span1 - span0, 1)
    pauses = [((orig[i][1] + orig[i + 1][0]) / 2 - span0) / span for i in range(len(orig) - 1)]
    plen = [orig[i + 1][0] - orig[i][1] for i in range(len(orig) - 1)]
    gpos = [(g0 + g1 / 2) / max(dub_ms, 1) for g0, g1 in dub_gaps]
    # the longest pauses first: they matter most to the eye
    order = sorted(range(len(pauses)), key=lambda i: -plen[i])
    taken: dict[int, int] = {}
    for i in order:
        lo = max([g for p, g in taken.items() if p < i], default=-1)
        hi = min([g for p, g in taken.items() if p > i], default=len(dub_gaps))
        best, score = None, None
        for g in range(lo + 1, hi):
            d = abs(gpos[g] - pauses[i])
            if d > MAX_SHIFT:
                continue
            sc = d - 0.1 * min(dub_gaps[g][1], 500) / 500
            if score is None or sc < score:
                best, score = g, sc
        if best is not None:
            taken[i] = best
    return sorted(taken.items())


def align(x: np.ndarray, words: list[dict], seg_start_ms: int, slot_ms: int,
          tempo: Callable[[np.ndarray, float], np.ndarray], sr: int = SR, min_tempo: float = MIN_TEMPO) -> tuple[np.ndarray | None, dict]:
    """The clip rebuilt so its parts start with the original's phrases, or (None, info) when nothing should change.
    min_tempo: the most this may slow a part (lower when the voice was not already asked to speak slower)."""
    min_tempo = max(MIN_TEMPO, min(1.0, min_tempo))
    if x.ndim == 1:
        x = x[:, None]
    dub_ms = int(len(x) * 1000 / sr)
    orig = phrases(words, seg_start_ms, slot_ms)
    info: dict = {"phrases": len(orig)}
    if dub_ms < 200 or slot_ms < 400:
        return None, info
    dg = gaps(x, sr)
    pairs = _match(orig, dg, dub_ms)
    if not pairs:
        # one block: start with the first word, slow a little if it ends clearly before the last word does
        lead = orig[0][0] if orig else 0
        span = (orig[-1][1] - lead) if orig else slot_ms
        if span <= 0 or (dub_ms >= SHORT * span and span - dub_ms <= AIM_MS):
            return _close_end(None, x, orig, slot_ms, info, sr)
        f = max(min_tempo, dub_ms / (0.97 * span))
        y = tempo(x, f)
        info.update(mode="whole", tempo=round(f, 3))
        return _close_end(_place([(y, lead)], slot_ms, sr), x, orig, slot_ms, info, sr)
    # cut the dub at the matched breaks
    cuts, parts, start = [], [], 0
    for _, g in pairs:
        g0, glen = dg[g]
        cuts.append((g0 + min(PAD_MS, glen // 2), g0 + glen - min(PAD_MS, glen // 2)))
    for a, b in cuts:
        parts.append(x[int(start * sr / 1000):int(a * sr / 1000)])
        start = b
    parts.append(x[int(start * sr / 1000):])
    # the original phrases grouped between the matched pauses
    bounds = [p for p, _ in pairs]
    groups, first = [], 0
    for p in bounds:
        groups.append((orig[first][0], orig[p][1]))
        first = p + 1
    groups.append((orig[first][0], orig[-1][1]))
    placed, slowed = [], []
    for part, (t0, t1) in zip(parts, groups):
        plen = int(len(part) * 1000 / sr)
        tlen = t1 - t0
        f = 1.0
        if plen > 150 and tlen > 0 and (plen < SHORT * tlen or tlen - plen > AIM_MS):
            f = max(min_tempo, plen / (0.97 * tlen))
            part = tempo(part, f)
        slowed.append(round(f, 3))
        placed.append((part, t0))
    info.update(mode="phrases", parts=len(parts), tempo=slowed, phrase_starts=[t for _, t in placed])
    return _close_end(_place(placed, slot_ms, sr), x, orig, slot_ms, info, sr)


def _voiced(y: np.ndarray, sr: int = SR) -> tuple[int, int]:
    """First and last moment (ms) the clip is audible."""
    hop = int(sr * FRAME_MS / 1000)
    n = len(y) // hop
    if n < 1:
        return 0, int(len(y) * 1000 / sr)
    m = np.abs(y[:n * hop, 0] if y.ndim == 2 else y[:n * hop]).astype(np.float64)
    e = np.sqrt((m.reshape(n, hop) ** 2).mean(axis=1) + 1e-12)
    db = 20 * np.log10(e)
    v = np.nonzero(db > max(np.percentile(db, 95) - 30.0, -60.0))[0]
    return (int(v[0]) * FRAME_MS, (int(v[-1]) + 1) * FRAME_MS) if len(v) else (0, n * FRAME_MS)


def _close_end(y: np.ndarray | None, x: np.ndarray, orig: list[tuple[int, int]], slot_ms: int, info: dict,
               sr: int = SR) -> tuple[np.ndarray | None, dict]:
    """When the dub still stops clearly before the mouth does, start it a little later (at most LATE_START_MS after
    the mouth starts), so both ends land within the 0.5 s goal. Records the remaining gaps in info."""
    cur = y if y is not None else x
    if cur.ndim == 1:
        cur = cur[:, None]
    if not orig:
        return y, info
    o0, o1 = orig[0][0], orig[-1][1]
    on, off = _voiced(cur, sr)
    early_end = o1 - off
    shift = 0
    if early_end > AIM_MS:
        shift = int(min(early_end - AIM_MS // 2, LATE_START_MS - (on - o0), slot_ms - len(cur) * 1000 / sr))
    if shift > 20:
        cur = np.concatenate([np.zeros((int(shift * sr / 1000), cur.shape[1]), dtype=np.float32), cur.astype(np.float32)])
        on, off = on + shift, off + shift
        info["late_start_ms"] = shift
        y = cur
    info["start_gap_ms"], info["end_gap_ms"] = on - o0, off - o1  # + = dub later than the original
    info["in_sync"] = abs(on - o0) <= SYNC_MS and abs(off - o1) <= SYNC_MS
    return y, info


def _place(parts: list[tuple[np.ndarray, int]], slot_ms: int, sr: int = SR) -> np.ndarray:
    """Lay the parts out on silence, each at its start (ms), never on top of the one before it, and a little earlier
    than its phrase when that keeps the line inside its slot."""
    gap = int(sr * 0.06)
    slot = int(slot_ms * sr / 1000)
    starts = [int(t * sr / 1000) for _, t in parts]
    limit = slot  # backwards: pull parts earlier (never before the line start) so the last one ends inside the slot
    for i in range(len(parts) - 1, -1, -1):
        starts[i] = max(0, min(starts[i], limit - len(parts[i][0])))
        limit = starts[i] - gap
    pos, at = 0, []
    for (part, _), s in zip(parts, starts):  # forwards: never on top of the part before
        s = max(s, pos + (gap if at else 0))
        at.append((s, part))
        pos = s + len(part)
    out = np.zeros((pos, parts[0][0].shape[1] if parts[0][0].ndim == 2 else 1), dtype=np.float32)
    for s, part in at:
        p = part if part.ndim == 2 else part[:, None]
        n = min(8 * sr // 1000, len(p) // 2)
        p = p.astype(np.float32).copy()
        if n >= 2:
            r = np.linspace(0, 1, n, dtype=np.float32)[:, None]
            p[:n] *= r
            p[-n:] *= r[::-1]
        out[s:s + len(p)] += p
    return out
