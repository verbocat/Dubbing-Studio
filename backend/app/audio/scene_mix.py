"""The database-free core of the mix: background clean-up and scene blend for a list of clips.

The mix step (pipeline/steps_audio.py) and the offline quality benchmark (scripts/dub_bench.py) both call these, so
the benchmark measures exactly the code the app runs.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from app.audio import blend, ff, mixer
from app.connectors.base import content_hash

log = logging.getLogger("pipeline")


@dataclass
class LineInfo:
    """What the blend needs to know about the line behind a clip."""
    speaker: str
    kind: str
    start_ms: int
    end_ms: int


def dub_regions(lines: list[tuple[str, str, int, int, str]]) -> list[tuple[int, int]]:
    """Where a dub voice replaces the actor: (start, end) ms of every generated or uploaded dialogue or sound line,
    to the end of its take when that runs past the line. `lines` = (kind, audio source, start_ms, end_ms, take path).
    The background clean-up removes the original voice more firmly there (audio/stem_clean.py)."""
    import soundfile as sf

    out = []
    for kind, source, a, b, path in lines:
        if kind not in ("dialogue", "effort_non_speech", "background_voice") or source == "original":
            continue
        try:
            i = sf.info(str(path))
            b = max(b, a + int(i.frames * 1000 / i.samplerate))
        except Exception:  # noqa: BLE001
            pass
        out.append((int(a), int(b)))
    return sorted(out)


def orig_voice(path: Path | str, start_ms: int, end_ms: int) -> np.ndarray:
    """The separated original voice between two times, stereo float32 at the mix rate (never loads the whole file)."""
    import soundfile as sf

    with sf.SoundFile(str(path)) as f:
        rate = f.samplerate
        f.seek(max(0, min(f.frames, int(start_ms * rate / 1000))))
        x = f.read(max(0, int((end_ms - start_ms) * rate / 1000)), dtype="float32", always_2d=True)
    if rate != ff.SR:
        import soxr

        x = soxr.resample(x, rate, ff.SR, quality="HQ")
    return x


def blend_clips(clips: list[mixer.ClipSpec], lines: dict[str, LineInfo], sources: dict[str, str], level: dict[str, float],
                vocals: Path | str, mode: str, cache_dir: Path, progress: Callable[[float], None] | None = None,
                log_name: str = "", original: Path | str | None = None) -> list[mixer.ClipSpec]:
    """Swap every generated or uploaded line for its scene-blended copy (cached in `cache_dir`). Lines that are the
    original actor's own sound (a kept laugh) are left as they are: they are already in the scene, and since the dub
    now sits at the actor's level they need no levelling either (sounds.level_gains lifted them to the old, too loud,
    dub level). Never raises: on any error the clips come back unblended."""
    vocals = Path(vocals)
    if mode == "off" or not vocals.exists():
        return clips
    todo = [c for c in clips if sources.get(c.seg_id) != "original" and c.seg_id in lines]
    if not todo:
        return clips

    def loader(c: mixer.ClipSpec):
        ln = lines[c.seg_id]
        return lambda: (ff.read_wav(c.path), orig_voice(vocals, ln.start_ms, ln.end_ms))

    def who(c: mixer.ClipSpec) -> str:
        return lines[c.seg_id].speaker or f"track:{c.track_id}"

    try:
        blines = [blend.Line(c.seg_id, who(c), loader(c), lines[c.seg_id].kind == "dialogue") for c in todo]
        looks, stats = blend.analyse(blines, mode)
        if not looks:
            return clips
        targets = {ln.seg_id: blend.line_target_db(looks[ln.speaker], stats[ln.seg_id].db_o, _sure(stats[ln.seg_id].db_o, original, lines[ln.seg_id]))
                   for ln in blines if ln.dialogue and ln.speaker in looks}
        gains = {sid: t - stats[sid].db_d for sid, t in targets.items() if t is not None and stats[sid].db_d is not None}
        shift: dict[str, float] = {}  # a speaker's laughs and sounds move with that speaker's dialogue
        for ln in blines:
            if ln.seg_id in gains:
                shift.setdefault(ln.speaker, []).append(gains[ln.seg_id])  # type: ignore[arg-type]
        shift = {k: float(np.median(v)) for k, v in shift.items()}
        for c in clips:
            if sources.get(c.seg_id) == "original":
                c.gain_db -= level.get(c.seg_id, 0.0)
        irs: dict[tuple, np.ndarray] = {}
        used: set[str] = set()
        cache_dir.mkdir(parents=True, exist_ok=True)
        for i, c in enumerate(todo):
            look = looks.get(who(c))
            if look is None:
                continue
            st_ = stats.get(c.seg_id)
            if c.seg_id in targets:
                target = targets[c.seg_id]
            else:  # a laugh or sound moves with its speaker's dialogue
                # (its levelling gain, kept on the clip, then puts it at the actor's own sound level)
                target = (st_.db_d + shift[who(c)]) if (st_ and st_.db_d is not None and who(c) in shift) else None
            tag = content_hash("blend", blend.VERSION, mode, c.path, look.key(), None if target is None else round(target, 1),
                               c.fade_in_ms, c.fade_out_ms)[:16]
            name = f"{c.seg_id}_{tag}.wav"
            out = cache_dir / name
            if not out.exists():
                ir = None
                if look.wet_db is not None:
                    ir = irs.get((look.rt60_ms, look.width))
                    if ir is None:
                        ir = irs[(look.rt60_ms, look.width)] = blend.room_ir(look.rt60_ms, look.width)
                y = blend.process(ff.read_wav(c.path), look, target, mode, ir, c.fade_in_ms, c.fade_out_ms)
                ff.write_wav(out, y, subtype="FLOAT")
            c.path, c.fade_in_ms, c.fade_out_ms = str(out), 0, 0
            used.add(name)
            if progress:
                progress((i + 1) / len(todo))
        forget_blends(cache_dir, used)
        log.info("scene blend (%s) for %s: %s", mode, log_name, {k[:8]: {"eq": [round(x, 1) for x in v.eq], "room_db": v.wet_db,
                                                                        "rt60": v.rt60_ms, "air_db": v.air_db, "pan": v.pan} for k, v in looks.items()})
    except Exception as exc:  # noqa: BLE001  the blend is an improvement, never a reason to fail the mix
        log.warning("scene blend skipped for %s: %s: %s", log_name, type(exc).__name__, str(exc)[:200])
    return clips


def _sure(voice_db: float | None, original: Path | str | None, ln: LineInfo) -> bool:
    """True when the separated voice carries (nearly) all of the original's level over the line: then a very quiet
    line really was spoken quietly, not lost by the separation."""
    if voice_db is None or not original or not Path(original).exists():
        return False
    try:
        full = blend.active_db(orig_voice(original, ln.start_ms, ln.end_ms))
    except Exception:  # noqa: BLE001
        return False
    return full is not None and full - voice_db <= blend.SURE_DB


def forget_blends(folder: Path, used: set[str]) -> None:
    """Blended copies are a cache: drop the ones this mix no longer uses (older takes, older settings)."""
    if not folder.exists():
        return
    for f in folder.glob("*.wav"):
        try:
            if f.name not in used and time.time() - f.stat().st_mtime > 600:
                f.unlink()
        except OSError:
            pass
