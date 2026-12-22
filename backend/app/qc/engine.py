"""QC engine (see QC_SPEC.md). Premix = dialogue only, postmix = final mix. Local checks run every time;
paid checks (round-trip speech recognition, back-translation) are opt-in and respect the budget guard."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
from sqlalchemy.orm import Session

from app.audio import ff, loudness, repair
from app.connectors import registry
from app.connectors.base import PermanentError, TransientError, run_connector
from app.core.text import glossary_pairs, numbers, strip_tags
from app.core.timebase import SR
from app.models import QcIssue, QcRun, Segment
from app.qc import mixcheck
from app.services.languages import get_language, normalize, script_ranges
from app.storage.local import get_storage

SEV_ORDER = {"blocker": 0, "major": 1, "minor": 2, "info": 3}
PROFANITY = {"en": {"damn", "shit", "fuck", "bastard"}, "hi": set()}


@dataclass
class Issue:
    area: str
    check: str
    severity: str
    message: str
    fix: str = ""
    segment_id: str | None = None
    at_ms: int = 0


def clip_stats(path: str) -> dict:
    x = ff.read_wav(path, SR, mono=True)[:, 0]
    if not len(x):
        return {"peak": 0.0, "rms_db": -120.0, "clicks": 0, "dropout": True}
    peak = float(np.abs(x).max())
    rms = float(np.sqrt(np.mean(x**2)))
    win = SR // 50
    n = len(x) // win
    if n >= 4:
        w = np.sqrt(np.mean(x[: n * win].reshape(n, win) ** 2, axis=1))
        voiced = w > max(1e-4, w.max() * 0.05)
        first, last = (np.argmax(voiced), len(voiced) - np.argmax(voiced[::-1]))
        inner = voiced[first:last]
        dropout = bool(len(inner) > 6 and (~inner).mean() > 0.5)
    else:
        dropout = rms < 1e-4
    # impulsive clicks only: the old rule (any big sample-to-sample jump) also counted loud "s" sounds and shouts
    clicks = len(mixcheck.find_clicks(x))
    # flattened peaks: short runs are redrawn automatically in the mix (audio/repair.py), only longer ones need a new take
    unfixable = repair.declip(x)[2] if peak >= repair.CLIP_LEVEL else 0
    return {"peak": peak, "rms_db": 20 * np.log10(rms + 1e-9), "clicks": clicks, "dropout": dropout, "clipped": unfixable}


def _script_ratio(text: str, lang: str) -> float | None:
    """Share of the letters that are in the dub language's own script (None when the script is unknown or mixed)."""
    rr = script_ranges(lang)
    letters = [c for c in strip_tags(text) if c.isalpha()]
    if not rr or not letters:
        return None
    return sum(1 for c in letters if any(a <= ord(c) <= b for a, b in rr)) / len(letters)


def check_segments(db: Session, project, segs: list[Segment], stage: str, opts: dict) -> list[Issue]:
    st = get_storage()
    out: list[Issue] = []
    dub = project.dub_lang
    L = get_language(dub)
    gloss = project.glossary or []
    by_spk: dict[str, list[Segment]] = {}
    for s in segs:
        by_spk.setdefault(s.speaker_id or "-", []).append(s)

    # --- same-speaker overlaps (blocker)
    for lst in by_spk.values():
        lst.sort(key=lambda s: s.start_ms)
        for a, b in zip(lst, lst[1:]):
            if b.start_ms < a.end_ms and a.kind == b.kind == "dialogue":
                out.append(Issue("timing", "same_speaker_overlap", "blocker",
                                 "Two lines of the same speaker overlap.", "Merge the lines or move one.", b.id, b.start_ms))

    loud: dict[str, list[float]] = {}
    per_seg_loud: dict[str, tuple[str, float]] = {}
    for s in segs:
        if s.kind == "effort_non_speech" or s.status == "rejected":
            continue
        tr = strip_tags(s.translation)
        # coverage
        if not tr:
            out.append(Issue("coverage", "missing_translation", "blocker", "This line has no translation.",
                             "Translate or write the line.", s.id, s.start_ms))
            continue
        if project.source_lang != dub and tr.strip().lower() == s.text.strip().lower():
            out.append(Issue("coverage", "untranslated", "major", "The line is identical to the source.", "Translate it.", s.id, s.start_ms))
        for g_src, g_dst in glossary_pairs(gloss):
            if g_src.lower() in s.text.lower() and g_dst.lower() not in tr.lower():
                out.append(Issue("coverage", "glossary", "minor", f"Glossary term '{g_src}' should read '{g_dst}'.",
                                 "Use the glossary term.", s.id, s.start_ms))
        if set(numbers(s.text)) - set(numbers(tr)) and project.source_lang != dub:
            out.append(Issue("coverage", "numbers", "major", "A number from the source is missing in the translation.",
                             "Keep all numbers.", s.id, s.start_ms))
        words = set(re.findall(r"\w+", tr.lower()))
        if words & PROFANITY.get(normalize(dub), set()):
            out.append(Issue("coverage", "profanity", "info", "Possible profanity or offensive wording.", "Review wording.", s.id, s.start_ms))
        if s.active_audio_id is None and s.status in ("approved", "audio_rendered", "needs_review"):
            out.append(Issue("speech", "no_audio", "blocker", "This line has no generated audio.", s.status_reason or "Regenerate the voice.", s.id, s.start_ms))
        # timing
        fit = s.fit or {}
        measured = fit.get("measured_ms") or 0
        slot = s.dur_ms
        if s.status == "needs_review":
            out.append(Issue("timing", "needs_review", "major", s.status_reason or "Flagged for review.", "Shorten or adjust the line.", s.id, s.start_ms))
        if measured and slot:
            eff = fit.get("final_ms") or measured
            over = eff - slot - int(fit.get("extend_ms", 0))
            if over > max(80, slot * 0.2):
                out.append(Issue("timing", "overrun", "major", f"The voice runs {over} ms past its slot.", "Shorten the text or extend the slot.", s.id, s.start_ms + slot))
            elif over > 40:
                out.append(Issue("timing", "overrun", "minor", f"The voice runs {over} ms past its slot.", "Shorten slightly.", s.id, s.start_ms + slot))
            ls = fit.get("lip_sync") if isinstance(fit.get("lip_sync"), dict) else {}
            if ls.get("in_sync") is False:  # the 0.5 s goal: dub and original start and end together
                g0, g1 = int(ls.get("start_gap_ms") or 0), int(ls.get("end_gap_ms") or 0)
                where = []
                if abs(g0) > 500:
                    where.append(f"starts {abs(g0) / 1000:.1f} s {'after' if g0 > 0 else 'before'}")
                if abs(g1) > 500:
                    where.append(f"ends {abs(g1) / 1000:.1f} s {'after' if g1 > 0 else 'before'}")
                out.append(Issue("timing", "lip_sync", "major", f"Out of lip sync: the voice {' and '.join(where) or 'is off'} the original "
                                 "(goal: within 0.5 s).", "Regenerate (a new pace is picked), or adjust the text or Speed.",
                                 s.id, s.start_ms))
            if (fit.get("rate", 1) * fit.get("tempo", 1)) > 1.3:
                out.append(Issue("timing", "excessive_speedup", "major", "The line was sped up a lot.", "Shorten the text instead.", s.id, s.start_ms))
        # speech: local audio checks
        if s.active_audio_id:
            from app.models import SegmentAudio

            a = db.get(SegmentAudio, s.active_audio_id)
            if a and st.exists(a.storage_key):
                path = str(st.path(a.storage_key))
                cs = clip_stats(path)
                if cs["dropout"] or cs["rms_db"] < -60:
                    out.append(Issue("speech", "silence_dropout", "blocker", "The generated clip is silent or has dropouts.", "Regenerate.", s.id, s.start_ms))
                if cs["clipped"]:
                    out.append(Issue("speech", "clipping", "major", "The take is distorted (flattened at full volume).", "Regenerate the line.", s.id, s.start_ms))
                if cs["clicks"] > 3:
                    out.append(Issue("speech", "clicks", "minor", "Clicks or pops detected.", "Regenerate.", s.id, s.start_ms))
                loud.setdefault(s.speaker_id or "-", []).append(cs["rms_db"])
                per_seg_loud[s.id] = (s.speaker_id or "-", cs["rms_db"])
                if opts.get("roundtrip") and opts.get("allow_paid", True):
                    out += _roundtrip(db, project, s, path, tr, dub)
        if opts.get("backtranslate") and tr:
            out += _backtranslate(project, s, tr)
        if tr and L.script != "Latin":  # Latin-script languages share letters with names and loanwords: no reliable check
            r = _script_ratio(tr, dub)
            if r is not None and r < 0.3 and len(tr) > 6:
                out.append(Issue("speech", "wrong_script", "major", "The text is not in the dub language script.", "Check the translation.", s.id, s.start_ms))

    # per-speaker consistency
    for sid, lst in loud.items():
        if len(lst) < 3:
            continue
        med = float(np.median(lst))
        for segid, (spk, v) in per_seg_loud.items():
            if spk == sid and abs(v - med) > 6:
                out.append(Issue("speech", "loudness_consistency", "minor", f"This line is {abs(v - med):.0f} dB off the speaker's usual level.",
                                 "Adjust line gain.", segid, 0))
    return out


def _roundtrip(db, project, s: Segment, path: str, tr: str, dub: str) -> list[Issue]:
    tc = registry.get("transcription")
    res = run_connector(tc, "roundtrip", lambda: tc.transcribe(path, dub, diarize=False), units=s.dur_ms / 1000, project_id=project.id)
    heard = " ".join(w.text for w in res.words)
    ratio = difflib.SequenceMatcher(a=re.sub(r"[^\w\s]", "", tr.lower()).split(), b=re.sub(r"[^\w\s]", "", heard.lower()).split()).ratio()
    if ratio < 0.6:
        return [Issue("speech", "roundtrip", "major", f"Speech check heard something different (match {ratio:.0%}): '{heard[:80]}'.", "Regenerate or respell.", s.id, s.start_ms)]
    if ratio < 0.85:
        return [Issue("speech", "roundtrip", "minor", f"Speech check match is {ratio:.0%}.", "Listen to the line.", s.id, s.start_ms)]
    return []


def _backtranslate(project, s: Segment, tr: str) -> list[Issue]:
    llm = registry.get("llm")
    try:
        bt = run_connector(llm, "back_translate", lambda: llm.back_translate(s.text, tr, project.source_lang, project.dub_lang),
                           units=1, project_id=project.id)
    except (TransientError, PermanentError, ValueError):
        return [Issue("translation", "unchecked", "minor", "The translation check could not run (AI service unavailable).", "Check the line by ear.", s.id, s.start_ms)]
    if bt.fidelity < 0.3:
        return [Issue("translation", "fidelity", "blocker", f"The translation may change the meaning ({bt.fidelity:.0%}). " + "; ".join(bt.issues), "Re-translate the line.", s.id, s.start_ms)]
    if bt.fidelity < 0.5:
        return [Issue("translation", "fidelity", "major", f"Low translation fidelity ({bt.fidelity:.0%}).", "Review the line.", s.id, s.start_ms)]
    if bt.fidelity < 0.7:
        return [Issue("translation", "fidelity", "minor", f"Fidelity {bt.fidelity:.0%}.", "Review the line.", s.id, s.start_ms)]
    return []


def check_mix(project, mix_info: dict, profile_name: str, custom: dict | None, source_duration_ms: int, orig_bg: str | None) -> list[Issue]:
    """Postmix: loudness, peaks, deliverable, stems and sync against the original background bed."""
    out: list[Issue] = []
    prof = loudness.get_profile(profile_name, custom)
    mix = mix_info["mix"]
    info = sf.info(mix)
    dur = int(round(info.frames * 1000 / info.samplerate))
    if info.samplerate != SR or info.channels != 2:
        out.append(Issue("deliverable", "format", "blocker", f"Mix is {info.samplerate} Hz / {info.channels} ch, expected 48000 Hz stereo.", "Re-render."))
    if abs(dur - source_duration_ms) > 25:
        out.append(Issue("timing", "total_duration", "blocker", f"Mix is {dur} ms but the video is {source_duration_ms} ms.", "Re-render the mix."))
    final = mix_info.get("final") or {}
    lufs = final.get("lufs", float("-inf"))
    meas_lufs = lufs
    if prof.dialogue_gated:
        d = loudness.measure(mix_info["dialogue"])
        meas_lufs = d["lufs"]
    if meas_lufs > -70:
        dev = abs(meas_lufs - prof.target_lufs)
        if dev > prof.tol_lu:
            sev = "blocker" if prof.flag_lu and dev > prof.flag_lu else "major"
            out.append(Issue("mix", "loudness", sev, f"Loudness {meas_lufs:.1f} LUFS is {dev:.1f} LU from the {prof.name} target {prof.target_lufs}.", "Adjust the mix level."))
    else:
        out.append(Issue("mix", "loudness", "blocker", "The mix is silent.", "Check tracks are not muted."))
    tp = final.get("true_peak", float("-inf"))
    if tp > prof.true_peak_max + 0.05:
        out.append(Issue("mix", "true_peak", "blocker", f"True peak {tp:.1f} dBTP is above {prof.true_peak_max}.", "Lower master level."))
    x_peak = 0.0
    with sf.SoundFile(mix) as f:
        while True:
            b = f.read(SR * 30, dtype="float32", always_2d=True)
            if not len(b):
                break
            x_peak = max(x_peak, float(np.abs(b).max()))
    if x_peak >= 0.9999:
        out.append(Issue("mix", "clipping", "blocker", "The mix clips.", "Lower master level."))
    # stems: equal length and sum equals mix
    lens = {k: sf.info(v).frames for k, v in mix_info["stems"].items()}
    lens["bed"] = sf.info(mix_info["bed"]).frames
    if len(set(lens.values())) > 1 or (lens and next(iter(lens.values())) != info.frames):
        out.append(Issue("deliverable", "stems_length", "blocker", "Stems and the mix have different lengths.", "Re-render."))
    else:
        err = _stem_sum_error(mix_info)
        if err > 1e-3:
            out.append(Issue("deliverable", "stems_sum", "major", f"Stems do not sum to the mix (error {err:.4f}).", "Re-render."))
    if orig_bg and abs(dur - source_duration_ms) <= 25:
        lag = _bed_lag_ms(mix_info["me_bed"], orig_bg)
        if lag is None:
            out.append(Issue("sync", "bed_sync", "minor", "Could not verify sync against the original background."))
        elif abs(lag) > 20:
            out.append(Issue("sync", "bed_sync", "blocker", f"The mix bed is shifted {lag:.0f} ms from the original background.", "Re-render; check start offset."))
    return out


def _stem_sum_error(mix_info: dict) -> float:
    err = 0.0
    files = [sf.SoundFile(p) for p in [*mix_info["stems"].values(), mix_info["bed"]]]
    with sf.SoundFile(mix_info["mix"]) as m:
        try:
            while True:
                b = m.read(SR * 20, dtype="float32", always_2d=True)
                if not len(b):
                    break
                tot = np.zeros_like(b)
                for f in files:
                    tot += f.read(len(b), dtype="float32", always_2d=True)[: len(b)]
                err = max(err, float(np.abs(tot - b).max()))
        finally:
            for f in files:
                f.close()
    return err


def _bed_lag_ms(a: str, b: str, max_s: int = 120) -> float | None:
    """Envelope cross-correlation of the first `max_s` seconds (cheap, streamed)."""
    def env(p):
        with sf.SoundFile(p) as f:
            x = f.read(min(f.frames, f.samplerate * max_s), dtype="float32", always_2d=True).mean(axis=1)
            sr = f.samplerate
        h = sr // 200  # 5 ms
        n = len(x) // h
        return np.abs(x[: n * h]).reshape(n, h).mean(axis=1)

    ea, eb = env(a), env(b)
    n = min(len(ea), len(eb))
    if n < 200 or ea[:n].std() < 1e-6 or eb[:n].std() < 1e-6:
        return None
    ea, eb = ea[:n] - ea[:n].mean(), eb[:n] - eb[:n].mean()
    maxlag = 100  # +-500 ms
    best = max(range(-maxlag, maxlag + 1, 1), key=lambda k: float(np.dot(ea[max(0, k): n + min(0, k)], eb[max(0, -k): n - max(0, k)]) if True else 0))
    return best * 5.0


def check_final_mix(db: Session, project, mix_info: dict) -> list[Issue]:
    """Listening checks on the finished mix against the original (qc/mixcheck.py): measured sync, level against the
    scene, level jumps, voice bleed, take glitches, speech holes, dead air. Free and local."""
    from app.models import SegmentAudio, Track

    st = get_storage()
    pid = project.id
    w = lambda rel: str(st.path(f"p/{pid}/work/{rel}"))  # noqa: E731
    need = {"original": w("audio48.wav"), "vocals": w("sep/vocals.wav"), "background": w("sep/background.wav")}
    if not all(Path(v).exists() for v in need.values()) or not mix_info.get("dialogue"):
        return []
    tracks = db.query(Track).filter_by(project_id=pid).all()
    any_solo = any(t.solo for t in tracks)
    silent = {t.id for t in tracks if t.mute or (any_solo and not t.solo)}
    default_track = next((t.id for t in tracks if t.type == "main_character"), tracks[0].id if tracks else "")
    segs = db.query(Segment).filter_by(project_id=pid).order_by(Segment.start_ms).all()
    lines = []
    for s in segs:
        clip = None
        if s.active_audio_id and s.status != "rejected":
            a = db.get(SegmentAudio, s.active_audio_id)
            if a and a.source != "original" and st.exists(a.storage_key):
                clip = str(st.path(a.storage_key))
        lines.append(mixcheck.MLine(s.id, s.speaker_id or "", s.kind, s.start_ms, s.end_ms, clip, (s.track_id or default_track) in silent))
    mo = (project.settings or {}).get("mix") or {}
    from app.pipeline.steps_audio import default_duck_db

    mm = mixcheck.measure(lines, dialogue=mix_info["dialogue"], bed=mix_info["bed"], mix=mix_info["mix"],
                          duck_db=float(mo.get("duck_db", default_duck_db(project))), duration_ms=project.duration_ms, **need)
    planned_off = {s.id for s in segs if isinstance((s.fit or {}).get("lip_sync"), dict) and s.fit["lip_sync"].get("in_sync") is False}
    out = []
    for d in mixcheck.issues(mm):
        if d["check"] == "sync_measured" and d["segment_id"] in planned_off:
            continue  # already reported as "Out of lip sync" from the line's own timing
        out.append(Issue(d["area"], d["check"], d["severity"], d["message"], d["fix"], d["segment_id"], d["at_ms"]))
    return out


MIX_CHECKS = ("sync_measured", "scene_level", "level_jump", "voice_bleed", "line_missing", "speech_hole", "dead_air",
              "glitch_clicks", "glitch_clipping", "glitch_gap", "glitch_noise", "glitch_silent")


def persist_mix_checks(db: Session, project_id: str, issues: list[Issue]) -> QcRun:
    """Store the final-mix listening checks after a mix: replaces only the previous listening-check findings, so the
    line checks and any waivers stay as they are."""
    for old in db.query(QcIssue).filter(QcIssue.project_id == project_id, QcIssue.status == "open", QcIssue.check.in_(MIX_CHECKS)):
        old.status = "fixed"
    run = QcRun(project_id=project_id, stage="mixcheck")
    db.add(run)
    db.flush()
    for i in issues:
        db.add(QcIssue(run_id=run.id, project_id=project_id, segment_id=i.segment_id, area=i.area, check=i.check,
                       severity=i.severity, at_ms=i.at_ms, message=i.message, fix=i.fix))
    run.summary = {k: sum(1 for i in issues if i.severity == k) for k in SEV_ORDER}
    db.flush()
    return run


def persist(db: Session, project_id: str, stage: str, issues: list[Issue], seg_scope: list[str] | None) -> QcRun:
    """Re-run on changed segments only: older open issues for those segments are marked fixed (superseded)."""
    q = db.query(QcIssue).filter(QcIssue.project_id == project_id, QcIssue.status == "open")
    if seg_scope is not None:
        q = q.filter(QcIssue.segment_id.in_(seg_scope))
    else:
        q = q.filter(QcIssue.area != "__never__")
    if seg_scope is not None or stage == "premix":
        q = q.filter(QcIssue.area.in_(["coverage", "timing", "speech", "translation"]))
    for old in q.all():
        old.status = "fixed"
    run = QcRun(project_id=project_id, stage=stage)
    db.add(run)
    db.flush()
    for i in issues:
        db.add(QcIssue(run_id=run.id, project_id=project_id, segment_id=i.segment_id, area=i.area, check=i.check,
                       severity=i.severity, at_ms=i.at_ms, message=i.message, fix=i.fix))
    counts = {k: sum(1 for i in issues if i.severity == k) for k in SEV_ORDER}
    run.summary = counts
    db.flush()
    return run


def open_blockers(db: Session, project_id: str) -> int:
    return db.query(QcIssue).filter_by(project_id=project_id, severity="blocker", status="open").count()
