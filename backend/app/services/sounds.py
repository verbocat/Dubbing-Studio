"""Non-speech vocal sounds (laughs, screams, sighs...) in the dub.

Why this exists: the dub mix holds the background stem plus the AI dialogue. A laugh that keeps the ORIGINAL actor's
sound next to AI dialogue sounds like two different people at two different levels. So, by default:

* a vocal sound is performed by the speaker's chosen dub voice (tags such as [laughs] on eleven_v3), placed at the
  original sound's start time and never longer than its slot (plus the free gap after it);
* every sound line, AI or original, is levelled at mix time so it sits where the original sound sat relative to that
  speaker's dialogue: a chuckle stays softer than the lines around it, a scream louder, both on the dub's level scale.

A project can still keep the original for any sound with an explicit rule in `non_speech_rules`
({"laughs": "leave"} or {"default": "leave"}), or per line by clearing the line's text in the editor.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from app.audio import ff
from app.core.text import strip_tags

SR = ff.SR

# keyword in the transcript's event label -> (tag the dub voice performs, the vocal sound it says, seconds per repeat)
_VOCAL: tuple[tuple[str, str, str, float], ...] = (
    ("chuckl", "chuckles", "heh heh", 1.2),
    ("giggl", "giggles", "hee hee", 1.0),
    ("laugh", "laughs", "ha ha ha", 1.2),
    ("scream", "screams", "Aaaah!", 2.0),
    ("shriek", "screams", "Aaaah!", 2.0),
    ("yell", "shouts", "Aaah!", 1.5),
    ("shout", "shouts", "Aaah!", 1.5),
    ("sob", "sobbing", "hmm... hmm...", 2.0),
    ("cry", "crying", "hmm... hmm...", 2.0),
    ("whimper", "whimpers", "mmm...", 1.5),
    ("sigh", "sighs", "haah...", 0.0),
    ("gasp", "gasps", "hah!", 0.0),
    ("groan", "groans", "uhhh...", 1.5),
    ("moan", "groans", "uhhh...", 1.5),
    ("grunt", "grunts", "hmph!", 0.0),
    ("cough", "coughs", "ahem ahem", 1.5),
    ("throat", "clears throat", "ahem", 0.0),
    ("pant", "panting", "hah... hah...", 1.5),
    ("breath", "exhales", "haah...", 0.0),
    ("snort", "scoffs", "hmph.", 0.0),
    ("scoff", "scoffs", "hmph.", 0.0),
    ("sniff", "sniffles", "hmm.", 0.0),
    ("yawn", "yawns", "aaahh...", 0.0),
    ("hum", "hums", "hmm hmm hmm", 1.5),
)
MAX_REPEATS = 4
TAIL_MS = 600  # a sound may ring on this far past its slot when nothing of the same speaker follows


def _key(label: str) -> str:
    return (label or "").strip("()[] \t").lower()


def _match(label: str) -> tuple[str, str, str, float] | None:
    low = _key(label)
    return next((m for m in _VOCAL if m[0] in low), None)


def tag_of(label: str) -> str:
    """The transcript's label as a voice tag: "(laughs)" -> "[laughs]" (round brackets would be read out loud)."""
    k = _key(label)
    return f"[{k}]" if k else ""


def is_vocal(label: str) -> bool:
    """A sound a person makes with their voice (so the dub voice should make it), not music, applause or a door."""
    return _match(label) is not None


def rule_for(label: str, rules: dict | None) -> str:
    """'dub' or 'leave'. An explicit project rule always wins; without one, vocal sounds are dubbed."""
    rules = rules or {}
    k = _key(label)
    if k in rules:
        return rules[k]
    if "default" in rules:
        return rules["default"]
    return "dub" if is_vocal(label) else "leave"


def tts_text(text: str, slot_ms: int) -> str:
    """What the voice is asked to say for a sound line. A bare tag ("[laughs]") becomes the tag plus the vocal sound,
    repeated to roughly fill the original slot; a line someone wrote out ("[laughs] हा हा") is left as written."""
    t = (text or "").strip()
    if not t or strip_tags(t).strip():
        return t
    m = _match(t)
    if not m:
        return t
    _, tag, said, per_s = m
    n = 1 if per_s <= 0 else max(1, min(MAX_REPEATS, round(slot_ms / 1000 / per_s)))
    return f"[{tag}] " + " ".join([said] * n)


def is_bare_tag(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and not strip_tags(t).strip()


def auto_upgradable(s, rules: dict | None) -> bool:
    """A sound line the old default ('leave') kept as the original, that nobody chose to keep, and that a dub voice
    can perform: it should now be dubbed."""
    return (s.kind == "effort_non_speech" and not (s.translation or "").strip() and s.speaker_id is not None
            and s.status != "rejected" and (s.status_reason or "") == "non-speech: leave"
            and rule_for(s.text, rules) == "dub")


def fit_clip(path: str | Path, slot_ms: int, room_ms: int) -> int | None:
    """Cut an AI sound that runs past its slot (plus the free room after it) with a short fade. Returns the new
    duration in ms, or None when nothing changed."""
    x = ff.read_wav(path, SR)
    limit = int(SR * (slot_ms + max(0, min(TAIL_MS, room_ms))) / 1000)
    if limit <= SR // 20 or len(x) <= limit:
        return None
    x = x[:limit].copy()
    n = min(len(x), int(SR * 0.12))
    x[-n:] *= np.linspace(1, 0, n, dtype=np.float32)[:, None]
    ff.write_wav(path, x)
    return int(len(x) * 1000 / SR)


# ---------------------------------------------------------------- levelling


def active_db(x: np.ndarray) -> float | None:
    """Loudness of the voiced part of a clip (dBFS): mean power of 20 ms frames within 20 dB of the loudest frame.
    Pauses and room tone are left out, so a short laugh and a long sentence compare fairly."""
    if x is None or not len(x):
        return None
    m = x.mean(axis=1) if x.ndim == 2 else x
    hop = SR // 50
    k = len(m) // hop
    if k < 1:
        return None
    p = (m[: k * hop].reshape(k, hop).astype(np.float64) ** 2).mean(axis=1)
    pdb = 10 * np.log10(p + 1e-12)
    top = pdb.max()
    if top < -60:
        return None
    keep = p[pdb > top - 20]
    return float(10 * np.log10(keep.mean() + 1e-12))


def _median(v: list[float]) -> float | None:
    v = [x for x in v if x is not None]
    return float(np.median(v)) if v else None


def _spread(items: list, k: int) -> list:
    if len(items) <= k:
        return items
    step = len(items) / k
    return [items[int(i * step)] for i in range(k)]


def level_gains(segs: list, audio_path, vocals_path: str | Path | None) -> dict[str, float]:
    """Extra gain (dB) for every sound line with audio, so it sits on the dub's level scale.

    target = this speaker's dub dialogue level + (original sound level - original dialogue level of the same speaker)
    `audio_path(seg)` returns the active clip's file path or None. Never raises for one bad clip."""
    vocals = Path(vocals_path) if vocals_path and Path(vocals_path).exists() else None
    sounds = [s for s in segs if s.kind == "effort_non_speech" and s.active_audio_id and s.speaker_id and s.status != "rejected"]
    if not sounds:
        return {}
    by_spk: dict[str, list] = {}
    for s in segs:
        if s.kind == "dialogue" and s.active_audio_id and s.speaker_id and s.status != "rejected":
            by_spk.setdefault(s.speaker_id, []).append(s)

    def clip_db(s) -> float | None:
        try:
            p = audio_path(s)
            return active_db(ff.read_wav(p, SR)) if p else None
        except Exception:  # noqa: BLE001
            return None

    def orig_db(s) -> float | None:
        if not vocals:
            return None
        try:
            return active_db(ff.read_slice(vocals, s.start_ms, s.end_ms))
        except Exception:  # noqa: BLE001
            return None

    ref: dict[str, tuple[float | None, float | None]] = {}
    out: dict[str, float] = {}
    for s in sounds:
        if s.speaker_id not in ref:
            lines = _spread(by_spk.get(s.speaker_id, []), 12)
            ref[s.speaker_id] = (_median([clip_db(x) for x in lines]), _median([orig_db(x) for x in lines]))
        dub_dlg, orig_dlg = ref[s.speaker_id]
        cur = clip_db(s)
        if dub_dlg is None or cur is None:
            continue
        o = orig_db(s)
        offset = (o - orig_dlg) if (o is not None and orig_dlg is not None) else -3.0
        offset = max(-12.0, min(6.0, offset))
        out[s.id] = round(max(-18.0, min(12.0, dub_dlg + offset - cur)), 2)
    return out

