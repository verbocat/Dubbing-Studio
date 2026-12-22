"""Dub quality benchmark: a fixed set of stored scenes, mixed with the app's own code and scored. Free and offline.

Every case in data/bench/<case>/ holds a frozen copy of one real project: the original audio, the separated voice and
background, every line's voice take and timing (manifest.json). Running the benchmark re-does the background clean-up,
scene blend and mix with the CURRENT code, then measures the result against the original (app/qc/mixcheck.py):
sync, level match, level jumps, tone, room, voice bleed, glitches, holes, loudness. No voice service is called, so
the takes never change and only the processing is being measured.

The first run saves data/bench/baseline.json. Every later run is compared with it and fails (exit code 1) if any
number got worse beyond a small tolerance, so a change cannot quietly lower the quality.

Usage (from the backend folder):
    .venv\\Scripts\\python scripts\\dub_bench.py                       # run all cases, compare with the baseline
    .venv\\Scripts\\python scripts\\dub_bench.py --save-baseline       # accept the current numbers as the new baseline
    .venv\\Scripts\\python scripts\\dub_bench.py --set mix.blend=off   # try a setting (A/B) without touching projects
    .venv\\Scripts\\python scripts\\dub_bench.py --snapshot "breaking bad" --name breaking_bad   # add a project as a case
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.audio import blend, loudness, mixer, scene_mix, stem_clean  # noqa: E402
from app.audio import fx as fxm  # noqa: E402
from app.qc import mixcheck  # noqa: E402

AUDIO_KINDS = ("dialogue", "background_voice", "effort_non_speech")  # same as pipeline/steps_audio.py

# metric: (direction, tolerance). "low" = lower is better, "high" = higher is better.
RULES = {
    "lines_missing": ("low", 0),
    "sync_in_goal_pct (higher better)": ("high", 5),
    "sync_median_offset_ms": ("low", 40),
    "level_jumps": ("low", 0),
    "line_level_spread_db": ("low", 0.5),
    "scene_level_error_db": ("low", 0.75),
    "tone_diff_db": ("low", 0.3),
    "room_gap_ms": ("low", 30),
    "voice_bleed": ("low", 0.03),
    "background_kept_db (higher better)": ("high", 1.0),
    "glitches": ("low", 0),
    "speech_holes": ("low", 0),
    "dead_air": ("low", 0),
    "loudness_error_lu": ("low", 0.5),
    "true_peak_over_db": ("low", 0.1),
}


def default_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "data" / "bench"


def _set(d: dict, dotted: str, value) -> None:
    keys = dotted.split(".")
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = value


def _parse(v: str):
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v


def run_case(case: Path, out: Path, overrides: dict) -> dict:
    man = json.loads((case / "manifest.json").read_text(encoding="utf-8"))
    settings = json.loads(json.dumps(man.get("settings") or {}))
    for k, v in overrides.items():
        _set(settings, k, v)
    mo = settings.get("mix") or {}
    mode = mo.get("blend", blend.DEFAULT_MODE)
    mode = mode if mode in blend.MODES else blend.DEFAULT_MODE
    out.mkdir(parents=True, exist_ok=True)
    original, vocals, raw_bg = (str(case / f"{n}.flac") for n in ("original", "vocals", "background"))
    t0 = time.time()
    # background: same rule as steps_audio.background_for_mix
    bg = raw_bg
    if mo.get("bg_clean", True):
        bg = str(out / f"background_clean_v{stem_clean.VERSION}.wav")
        regions = scene_mix.dub_regions([(s["kind"], s.get("source") or "", s["start_ms"], s["end_ms"], str(case / s["clip"]))
                                         for s in man["segments"] if s.get("clip") and s.get("status") != "rejected"])
        stem_clean.clean_background(original, vocals, raw_bg, bg, regions=regions)
    tracks = sorted(man["tracks"], key=lambda t: t.get("order", 0))
    tspecs = [mixer.TrackSpec(t["id"], t.get("gain_db") or 0.0, t.get("pan") or 0.0, bool(t.get("mute")), bool(t.get("solo")),
                              bool(t.get("ducks_background", True))) for t in tracks]
    default_track = next((t["id"] for t in tracks if t.get("type") == "main_character"), tracks[0]["id"] if tracks else "")
    segs = man["segments"]
    clips, sources, lines = [], {}, {}
    for s in segs:
        if s["kind"] not in AUDIO_KINDS or not s.get("clip") or s.get("status") == "rejected":
            continue
        sources[s["id"]] = s.get("source") or ""
        lines[s["id"]] = scene_mix.LineInfo(s.get("speaker_id") or "", s["kind"], s["start_ms"], s["end_ms"])
        clips.append(mixer.ClipSpec(track_id=s.get("track_id") or default_track, start_ms=s["start_ms"], path=str(case / s["clip"]),
                                    gain_db=s.get("gain_db") or 0.0, fade_out_ms=max(s.get("cut_off_ms") or 0, s.get("fade_out_ms") or 0),
                                    fade_in_ms=s.get("fade_in_ms") or 0, seg_id=s["id"]))
    level = _sound_levels(segs, case, vocals)
    for c in clips:
        c.gain_db += level.get(c.seg_id, 0.0)
    clips = scene_mix.blend_clips(clips, lines, sources, level, vocals, mode, out / "blend", log_name=case.name, original=original)
    duck = float(mo.get("duck_db", 4.0 if mode != "off" else 12.0))
    opt = mixer.MixOptions(duck_db=duck, profile=settings.get("qc_profile", "web"), custom_profile=settings.get("custom_profile"),
                           bed_gain_db=float(mo.get("bed_gain_db", 0)))
    res = mixer.render(man["duration_ms"], tspecs, clips, bg, str(out / "mix"), opt)
    t_mix = time.time() - t0
    muted = {t.id for t in tspecs if t.mute}
    mlines = [mixcheck.MLine(s["id"], s.get("speaker_id") or "", s["kind"], s["start_ms"], s["end_ms"],
                             str(case / s["clip"]) if s.get("clip") and s.get("status") != "rejected" else None,
                             (s.get("track_id") or default_track) in muted) for s in segs]
    mm = mixcheck.measure(mlines, original=original, vocals=vocals, background=raw_bg, dialogue=res.dialogue, bed=res.bed,
                          mix=res.mix, duck_db=duck, duration_ms=man["duration_ms"])
    card = mixcheck.scorecard(mm, res.final)
    prof = loudness.get_profile(opt.profile, opt.custom_profile)
    dub_room, orig_room = card.get("room_decay_dub_ms"), card.get("room_decay_orig_ms")
    card["room_gap_ms"] = None if dub_room is None or orig_room is None else round(abs(dub_room - orig_room), 0)
    if card.get("lufs") is not None:
        card["loudness_error_lu"] = round(abs(card["lufs"] - prof.target_lufs), 1)
        card["true_peak_over_db"] = round(max(0.0, (card.get("true_peak_db") or -99) - prof.true_peak_max), 1)
    card["mix_seconds"] = round(t_mix, 1)
    findings = mixcheck.issues(mm)
    (out / "findings.json").write_text(json.dumps(findings, ensure_ascii=False, indent=1), encoding="utf-8")
    _video(case, res.mix, out)
    return card


def _sound_levels(segs: list[dict], case: Path, vocals: str) -> dict[str, float]:
    from app.services import sounds

    objs = [SimpleNamespace(id=s["id"], kind=s["kind"], speaker_id=s.get("speaker_id"), status=s.get("status"),
                            start_ms=s["start_ms"], end_ms=s["end_ms"], active_audio_id=s["id"] if s.get("clip") else None,
                            clip=s.get("clip")) for s in segs]
    try:
        return sounds.level_gains(objs, lambda o: (case / o.clip) if o.clip else None, vocals)
    except Exception:  # noqa: BLE001
        return {}


def _video(case: Path, mix: str, out: Path) -> None:
    """A listening copy (m4a) of the mix, next to the scorecard."""
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mix, "-c:a", "aac", "-b:a", "192k", str(out / "mix.m4a")], check=True, timeout=600)
    except Exception:  # noqa: BLE001
        pass


def compare(cur: dict, base: dict) -> list[str]:
    worse = []
    for case, card in cur.items():
        b = base.get(case)
        if not b:
            continue
        for m, (way, tol) in RULES.items():
            x, y = card.get(m), b.get(m)
            if x is None or y is None:
                continue
            if (way == "low" and x > y + tol) or (way == "high" and x < y - tol):
                worse.append(f"{case}: {m} {y} -> {x}")
    return worse


def table(cards: dict, base: dict) -> str:
    keys = [k for k in next(iter(cards.values())).keys()]
    names = list(cards)
    w = max(len(k) for k in keys) + 2
    rows = ["".ljust(w) + "".join(n[:22].rjust(24) for n in names)]
    for k in keys:
        cells = []
        for n in names:
            v, b = cards[n].get(k), (base.get(n) or {}).get(k)
            cell = "-" if v is None else str(v)
            if b is not None and v is not None and b != v and k in RULES:
                cell += f" (was {b})"
            cells.append(cell.rjust(24))
        rows.append(k.ljust(w) + "".join(cells))
    return "\n".join(rows)


def snapshot(project_name: str, name: str, bench: Path) -> None:
    """Freeze one project as a benchmark case (copies its audio; the project itself is not changed)."""
    from app.audio import ff
    from app.db.base import SessionLocal
    from app.models import Project, Segment, SegmentAudio, Speaker, Track
    from app.storage.local import get_storage

    db = SessionLocal()
    st = get_storage()
    p = db.query(Project).filter(Project.name == project_name).first()
    if not p:
        raise SystemExit(f"No project named {project_name!r}.")
    o = bench / name
    (o / "clips").mkdir(parents=True, exist_ok=True)
    for n, rel in (("original", "audio48.wav"), ("vocals", "sep/vocals.wav"), ("background", "sep/background.wav")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(st.path(f"p/{p.id}/work/{rel}")), "-c:a", "flac", "-sample_fmt", "s16",
                        str(o / f"{n}.flac")], check=True)
    segs = []
    for s in db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms):
        d = {k: getattr(s, k) for k in ("id", "speaker_id", "track_id", "kind", "start_ms", "end_ms", "gain_db", "fade_in_ms",
                                         "fade_out_ms", "cut_off_ms", "status", "text", "translation")}
        d["fit"], d["clip"] = s.fit or {}, None
        a = db.get(SegmentAudio, s.active_audio_id) if s.active_audio_id else None
        if a and st.exists(a.storage_key) and s.status != "rejected":
            src = st.path(a.storage_key)
            tweaks = fxm.clean(s.fx)
            if tweaks:  # the same copy the mix uses
                tmp = o / "clips" / f"{s.id}_fx.wav"
                fxm.render(src, tmp, tweaks)
                src = tmp
            x = ff.read_wav(src, ff.SR)
            import soundfile as sf

            sf.write(str(o / "clips" / f"{s.id}.flac"), x, ff.SR, subtype="PCM_24")
            if tweaks:
                (o / "clips" / f"{s.id}_fx.wav").unlink(missing_ok=True)
            d["clip"], d["source"] = f"clips/{s.id}.flac", a.source
        segs.append(d)
    tracks = [{"id": t.id, "name": t.name, "type": t.type, "order": t.order, "gain_db": t.gain_db, "pan": t.pan, "mute": t.mute,
               "solo": t.solo, "ducks_background": t.ducks_background} for t in db.query(Track).filter_by(project_id=p.id)]
    spk = [{"id": s.id, "label": s.label, "name": s.name, "gender": s.gender, "age": s.age} for s in db.query(Speaker).filter_by(project_id=p.id)]
    stg = p.settings or {}
    man = {"name": p.name, "project_id": p.id, "duration_ms": p.duration_ms, "source_lang": p.source_lang, "dub_lang": p.dub_lang,
           "settings": {"mix": stg.get("mix") or {}, "qc_profile": stg.get("qc_profile", "web")}, "tracks": tracks, "speakers": spk, "segments": segs}
    (o / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"Saved case {name}: {sum(1 for s in segs if s['clip'])} lines with audio.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cases", nargs="*", help="case folder names (default: all)")
    ap.add_argument("--dir", type=Path, default=default_dir())
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="project setting override, e.g. mix.blend=off")
    ap.add_argument("--snapshot", metavar="PROJECT_NAME")
    ap.add_argument("--name", help="case name for --snapshot")
    a = ap.parse_args()
    bench: Path = a.dir
    if a.snapshot:
        snapshot(a.snapshot, a.name or a.snapshot.lower().replace(" ", "_"), bench)
        return 0
    cases = [bench / c for c in a.cases] if a.cases else sorted(p for p in bench.iterdir() if (p / "manifest.json").exists())
    if not cases:
        print(f"No cases in {bench}. Add one with --snapshot.")
        return 2
    overrides = dict((kv.split("=", 1)[0], _parse(kv.split("=", 1)[1])) for kv in a.set)
    out_root = bench / "_out"
    cards = {}
    for c in cases:
        print(f"Running {c.name} ...", flush=True)
        out = out_root / c.name
        shutil.rmtree(out / "mix", ignore_errors=True)
        cards[c.name] = run_case(c, out, overrides)
    base_file = bench / "baseline.json"
    base = json.loads(base_file.read_text(encoding="utf-8")) if base_file.exists() else {}
    (out_root / "scorecard.json").write_text(json.dumps(cards, indent=1), encoding="utf-8")
    print()
    print(table(cards, base))
    print(f"\nListening copies and findings: {out_root}")
    if a.save_baseline or (not base and not overrides):
        base_file.write_text(json.dumps({**base, **cards}, indent=1), encoding="utf-8")
        print(f"Baseline saved: {base_file}")
        return 0
    worse = compare(cards, base)
    if worse:
        print("\nWORSE than the baseline:\n  " + "\n  ".join(worse))
        return 1
    print("\nNo number is worse than the baseline.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
