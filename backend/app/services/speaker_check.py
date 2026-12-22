"""Checks on a speaker's profile from their own audio, with no AI and no paid call.

The AI helper judges gender, age and manner from a voice sample, the picture and the script. It can be wrong, and the
speaker split (diarization) can be wrong too. Measuring the voice itself catches the cases that matter most for casting:

- clean sample: only words this speaker says alone (no other speaker talking over them, no laugh or retching tag), so
  neither the AI helper nor the measurements hear somebody else;
- too little speech: one short line or a scream gives no reliable voice profile; the casting is told not to trust it;
- the profile against the voice: a "grown man" whose natural voice measures like a woman or a child (or the reverse) is
  flagged for the user to check, in live action only (a cartoon voice is pitched however the character needs);
- two people under one speaker: the speaker's lines fall into two clearly different voices (pitch far apart) and the
  higher one is not simply the same person shouting (shouting is louder); flagged for the user to check.

Everything here is a warning for the user and a hint for the casting; nothing is changed by itself. Never raises.
"""
from __future__ import annotations

import logging
import math

import numpy as np

log = logging.getLogger("speaker_check")

MIN_SPEECH_S = 3.0  # less than this much speech and the voice profile is a best guess
MIN_VOICED_S = 1.5  # the same, for clear voice measured (see voice_audition.MIN_VOICED_S)
TWO_VOICES_RATIO = 1.45  # two groups of lines this far apart in pitch sound like two different people...
SHOUT_DB = 3.0  # ...unless the higher group is this much louder: then it is the same person shouting
MAN_MAX_NATURAL_HZ = 190.0  # a grown man's natural speaking voice above this sounds like a woman or a child
WOMAN_MIN_NATURAL_HZ = 135.0
CHILD_MIN_NATURAL_HZ = 170.0


def _overlaps(a: int, b: int, spans: list[tuple[int, int]]) -> bool:
    return any(a < y and x < b for x, y in spans)


def clean_words(words: list, label: str, events: list | None = None) -> list:
    """This speaker's words that nobody else talks over and that are not inside a sound tag (a laugh, retching...). Falls
    back to all their words when nothing clean is left, so a speaker who always overlaps still gets a sample."""
    mine = [w for w in words if w.speaker == label]
    others = [(w.start_ms, w.end_ms) for w in words if w.speaker != label]
    tags = [(e.start_ms, e.end_ms) for e in (events or [])]
    clean = [w for w in mine if not _overlaps(w.start_ms, w.end_ms, others) and not _overlaps(w.start_ms, w.end_ms, tags)]
    return clean or mine


def runs(words: list, label: str, gap_ms: int = 400) -> list[list[int]]:
    """This speaker's talking runs [start_ms, end_ms] in time order."""
    out: list[list[int]] = []
    for w in sorted((w for w in words if w.speaker == label), key=lambda w: w.start_ms):
        if out and w.start_ms - out[-1][1] < gap_ms:
            out[-1][1] = max(out[-1][1], w.end_ms)
        else:
            out.append([w.start_ms, w.end_ms])
    return out


def _run_voices(vocals: str, spans: list[list[int]]) -> list[dict]:
    """Pitch and loudness of each run long enough to measure, read from the separated vocals."""
    import tempfile
    from pathlib import Path

    import soundfile as sf

    from app.audio import ff
    from app.audio.pitch import voice_features

    out = []
    for a, b in spans:
        if b - a < 500:
            continue
        x = ff.read_slice(vocals, a, b, sr=16000)
        x = np.asarray(x, dtype=np.float32)
        if x.ndim > 1:
            x = x.mean(axis=1)
        if not len(x):
            continue
        fd, tmp = tempfile.mkstemp(suffix=".wav")
        import os

        os.close(fd)
        try:
            sf.write(tmp, x, 16000)
            f = voice_features(tmp)
        finally:
            Path(tmp).unlink(missing_ok=True)
        if f.get("pitch_hz"):
            rms = float(np.sqrt(np.mean(x ** 2)))
            out.append({"start_ms": a, "end_ms": b, "pitch_hz": f["pitch_hz"], "db": 20 * math.log10(rms + 1e-9)})
    return out


def two_voices(run_voices: list[dict]) -> dict | None:
    """Two clearly different voices among one speaker's runs: the split with the widest pitch gap, both sides with at least two
    runs, far apart in pitch, and the higher side not simply louder (shouting). None when it looks like one person."""
    rv = sorted(run_voices, key=lambda r: r["pitch_hz"])
    if len(rv) < 4:
        return None
    best = None
    for i in range(2, len(rv) - 1):
        gap = math.log(rv[i]["pitch_hz"] / rv[i - 1]["pitch_hz"])
        if best is None or gap > best[0]:
            best = (gap, i)
    i = best[1]
    lo, hi = rv[:i], rv[i:]
    if len(hi) < 2:
        return None
    lo_hz, hi_hz = float(np.median([r["pitch_hz"] for r in lo])), float(np.median([r["pitch_hz"] for r in hi]))
    if hi_hz / lo_hz < TWO_VOICES_RATIO:
        return None
    louder = float(np.mean([r["db"] for r in hi]) - np.mean([r["db"] for r in lo]))
    if louder >= SHOUT_DB:
        return None  # the same person raising their voice
    return {"low_hz": round(lo_hz), "high_hz": round(hi_hz), "high_lines_at_s": [round(r["start_ms"] / 1000, 1) for r in hi][:6]}


def profile_checks(gender: str, age: str, natural_hz: float | None, stylised: bool) -> list[str]:
    """Plain warnings when the measured voice disagrees with the profile (live action only)."""
    if stylised or not natural_hz:
        return []
    g, a = (gender or "").lower(), (age or "").lower()
    hz = natural_hz
    if g == "male" and a in ("adult", "senior") and hz > MAN_MAX_NATURAL_HZ:
        return [f"The voice measures {hz:.0f} Hz, high for a grown man: it may be a woman, a child or a teenager."]
    if g == "female" and a in ("adult", "senior", "young") and hz < WOMAN_MIN_NATURAL_HZ:
        return [f"The voice measures {hz:.0f} Hz, low for a woman: it may be a man."]
    if a == "child" and hz < CHILD_MIN_NATURAL_HZ:
        return [f"The voice measures {hz:.0f} Hz, low for a child: it may be a teenager or a grown-up."]
    return []


def check(pid: str, tr, label: str, gender: str, age: str, content: dict | None) -> dict:
    """What the speaker's own audio says about their profile: {"measured": {...}, "speech_s", "little_speech",
    "two_voices": {...} or absent, "checks": [plain warnings]}. {} when there is no audio."""
    from app.pipeline.steps_media import _voice_sample, work
    from app.services.voice_audition import natural_pitch, stylised
    from app.storage.local import get_storage

    out: dict = {}
    try:
        words = clean_words(tr.words, label, getattr(tr, "events", None))
        speech_s = sum(b - a for a, b in runs(words, label)) / 1000
        out["speech_s"] = round(speech_s, 1)
        sample = _voice_sample(pid, tr.words, label, max_s=30.0, min_s=0.3, events=getattr(tr, "events", None))
        meas: dict = {}
        if sample:
            from pathlib import Path

            from app.audio.pitch import voice_features

            try:
                meas = voice_features(sample)
            finally:
                Path(sample).unlink(missing_ok=True)
        out["measured"] = meas
        voiced = float(meas.get("voiced_s") or 0)
        checks: list[str] = []
        if speech_s < MIN_SPEECH_S or voiced < MIN_VOICED_S:
            out["little_speech"] = True
            checks.append(f"Only {speech_s:.1f} s of clear speech: the voice profile is a best guess. Please listen to this voice.")
        else:
            checks += profile_checks(gender, age, natural_pitch(meas), stylised(content))
        vocals = get_storage().path(work(pid, "sep/vocals.wav"))
        if vocals.exists() and speech_s >= 6:
            tv = two_voices(_run_voices(str(vocals), runs(words, label)))
            if tv:
                out["two_voices"] = tv
                checks.append(f"This speaker's lines sound like two different voices (about {tv['low_hz']} Hz and {tv['high_hz']} Hz; "
                              f"the higher one at {', '.join(str(x) for x in tv['high_lines_at_s'])} s). Two people may have been joined "
                              "into one speaker: please listen and move the other person's lines to another speaker.")
        out["checks"] = checks
    except Exception as exc:  # noqa: BLE001  a check that cannot run must never stop the dub
        log.warning("speaker check skipped for %s: %s", label, exc)
        out.setdefault("checks", [])
    return out


def apply(s, result: dict) -> None:
    """Keep the check on the speaker's profile; a warning asks the user to confirm (unless they set the profile by hand)."""
    prof = dict((s.settings or {}).get("profile") or {})
    if not result:
        return
    prof["voice_check"] = {k: v for k, v in result.items() if k != "checks"}
    if prof.get("source") == "manual":
        prof["checks"] = []
    else:
        prof["checks"] = result.get("checks") or []
        if prof["checks"]:
            prof["needs_confirmation"] = True
    s.settings = {**(s.settings or {}), "profile": prof}
