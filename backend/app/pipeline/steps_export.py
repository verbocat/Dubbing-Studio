"""Steps 13-14: postmix QC gate + export, download readiness."""
from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import ff
from app.connectors.base import content_hash
from app.exports import builders, subtitles
from app.models import Artifact, Project, QcIssue, Segment, Speaker, Track
from app.pipeline.context import Ctx, Pause, get_artifact, put_artifact
from app.qc import engine
from app.services.common import pkey
from app.services.languages import get_language, name_of
from app.storage.local import get_storage

log = logging.getLogger("pipeline")


def h_qc_export(db, c: Ctx) -> str:
    return content_hash("qc_export", c.chain, c.job_id)


def _cues(segs: list[Segment], lang_kind: str, lang: str, p: Project) -> list[subtitles.Cue]:
    items = []
    for s in segs:
        if s.kind == "background_voice" and not (p.settings or {}).get("subs_background"):
            continue
        if s.kind == "effort_non_speech":
            continue
        if lang_kind == "source":
            t = s.text
        elif lang_kind == "dub":
            t = s.translation
        else:
            t = (s.extra_translations or {}).get(lang, "")
        items.append((s.start_ms, s.end_ms, t, s.id))
    return subtitles.build_cues(items, lang)


def run_qc_export(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    if superseded(db, c):
        return {"exported": False, "skipped": "a newer line edit will export again"}
    st = get_storage()
    art = get_artifact(db, p.id, "mix")
    mix_info = st.relocate_all(art.meta, p.id)  # full paths saved before a folder rename still resolve
    c.progress(0.05, "Final checks", force=True)
    segs = db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms, Segment.end_ms).all()
    spk = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    tracks = db.query(Track).filter_by(project_id=p.id).order_by(Track.order).all()
    stg = p.settings or {}
    orig_bg = str(st.path(pkey(p.id, "work", "sep", "background.wav")))
    issues = engine.check_segments(db, p, segs, "postmix", stg.get("qc") or {})
    issues += engine.check_mix(p, mix_info, stg.get("qc_profile", "web"), stg.get("custom_profile"), p.duration_ms, orig_bg)
    try:
        issues += engine.check_final_mix(db, p, mix_info)
    except Exception as exc:  # noqa: BLE001  the listening checks only ever add findings; they never block on their own error
        log.warning("listening checks skipped for %s: %s", p.id, exc)
    engine.persist(db, p.id, "postmix", issues, None)
    db.flush()
    if engine.open_blockers(db, p.id) > 0:
        p.state = "qc_blocked"
        raise Pause("QC found blockers. Fix them or ask a coordinator to waive them, then export again.", "qc_blocked")
    export_files(db, p, c)
    return {"exported": True}


def _add_subtitle_tracks(video: Path, tracks: list[tuple[Path, str, str]], default: str, dub_lang: str) -> None:
    """Put every subtitle language inside the dubbed video as a track the viewer can switch on (VLC, most players).
    `default` is the language shown at start ("" = none, the viewer switches one on). Never fatal: on any error the
    video stays as it was, and the separate .srt/.vtt files are always there."""
    tmp = video.with_name(video.stem + "_subs.mp4")
    args = ["-i", str(video)]
    for path, _, _ in tracks:
        args += ["-i", str(path)]
    args += ["-map", "0:v", "-map", "0:a"]
    for i in range(len(tracks)):
        args += ["-map", f"{i + 1}:0"]
    args += ["-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text", "-metadata:s:a:0", f"language={_iso3(dub_lang)}"]
    for i, (_, lang, title) in enumerate(tracks):
        args += [f"-metadata:s:s:{i}", f"language={_iso3(lang)}", f"-metadata:s:s:{i}", f"title={title}",
                 f"-disposition:s:{i}", "default" if default and lang == default else "0"]
    try:
        ff.ffmpeg([*args, str(tmp)], timeout=7200)
        tmp.replace(video)
    except Exception as exc:  # noqa: BLE001
        log.warning("subtitle tracks not added to the video: %s", str(exc)[:200])
        tmp.unlink(missing_ok=True)


def _iso3(code: str) -> str:
    L = get_language(code)
    return L.iso3[0] if L.iso3 else "und"


def export_files(db: Session, p: Project, c: Ctx | None = None) -> list[str]:
    """Write every deliverable. Also used by the manual 'export now' endpoint after waivers."""
    st = get_storage()
    art = get_artifact(db, p.id, "mix")
    info = st.relocate_all(art.meta, p.id)  # full paths saved before a folder rename still resolve
    segs = db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms, Segment.end_ms).all()
    spk = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    tracks = db.query(Track).filter_by(project_id=p.id).order_by(Track.order).all()
    issues = db.query(QcIssue).filter_by(project_id=p.id).all()
    out = pkey(p.id, "export")
    files: dict[str, str] = {}

    def w(name: str, data: bytes):
        st.write_bytes(f"{out}/{name}", data)
        files[name] = f"{out}/{name}"

    def prog(f, m):
        if c:
            c.progress(f, m)

    mix = info["mix"]
    prog(0.15, "Encoding audio")
    d = st.ensure_parent(f"{out}/x.wav").parent
    # every encode below is independent of the others: run them side by side (same commands, same files)
    encodes: list[tuple[str, list[str], int]] = [
        ("dub_audio.wav", ["-i", mix, "-c:a", "pcm_s24le", str(d / "dub_audio.wav")], 3600),
        ("dub_audio.mp3", ["-i", mix, "-c:a", "libmp3lame", "-q:a", "2", str(d / "dub_audio.mp3")], 3600),
        ("dub_audio.m4a", ["-i", mix, "-c:a", "aac", "-b:a", "192k", str(d / "dub_audio.m4a")], 3600),
    ]
    # stems and the music-and-effects bed (all the same length, sample-aligned)
    names = {t.id: t.name for t in tracks}
    for tid, path in info["stems"].items():
        safe = "".join(ch if ch.isalnum() else "_" for ch in names.get(tid, tid))
        encodes.append((f"stem_{safe}.wav", ["-i", path, "-c:a", "pcm_s24le", str(d / f"stem_{safe}.wav")], 3600))
    for n, key in (("stem_dialogue.wav", "dialogue"), ("music_and_effects_bed.wav", "me_bed"), ("background_ducked.wav", "bed")):
        encodes.append((n, ["-i", info[key], "-c:a", "pcm_s24le", str(d / n)], 3600))
    # dubbed video: picture copied, new audio muxed
    media = db.get(__import__("app.models", fromlist=["MediaAsset"]).MediaAsset, p.media_asset_id)
    if (p.settings or {}).get("has_video") and media:
        off = ["-itsoffset", f"{p.start_offset_ms / 1000:.3f}"] if p.start_offset_ms else []
        encodes.append(("dubbed_video.mp4", ["-i", str(st.path(media.storage_key)), *off, "-i", mix, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                                             "-c:a", "aac", "-b:a", "192k", "-shortest", str(d / "dubbed_video.mp4")], 7200))
    _run_parallel(encodes, prog)
    for n, _, _ in encodes:
        files[n] = f"{out}/{n}"
    prog(0.7, "Writing subtitles and scripts")
    subs: list[tuple[str, str, str]] = []  # (srt file name, language code, title) for the subtitle tracks inside the video
    src_cues = _cues(segs, "source", p.source_lang, p)
    w(f"subtitles_{p.source_lang}_source.srt", subtitles.to_srt(src_cues).encode("utf-8"))
    w(f"subtitles_{p.source_lang}_source.vtt", subtitles.to_vtt(src_cues).encode("utf-8"))
    dub = _cues(segs, "dub", p.dub_lang, p)
    w(f"subtitles_{p.dub_lang}_dub.srt", subtitles.to_srt(dub).encode("utf-8"))
    w(f"subtitles_{p.dub_lang}_dub.vtt", subtitles.to_vtt(dub).encode("utf-8"))
    if dub:
        subs.append((f"subtitles_{p.dub_lang}_dub.srt", p.dub_lang, f"{name_of(p.dub_lang)} (dub)"))
    if src_cues:
        subs.append((f"subtitles_{p.source_lang}_source.srt", p.source_lang, f"{name_of(p.source_lang)} (original)"))
    for lang in p.subtitle_langs or []:
        if lang in (p.source_lang, p.dub_lang):
            continue
        cs = _cues(segs, "extra", lang, p)
        w(f"subtitles_{lang}.srt", subtitles.to_srt(cs).encode("utf-8"))
        w(f"subtitles_{lang}.vtt", subtitles.to_vtt(cs).encode("utf-8"))
        if cs:
            subs.append((f"subtitles_{lang}.srt", lang, name_of(lang)))
    if "dubbed_video.mp4" in files and subs:
        _add_subtitle_tracks(d / "dubbed_video.mp4", [(d / n, lang, title) for n, lang, title in subs],
                             (p.settings or {}).get("subtitle_default", ""), p.dub_lang)
    rows = builders.script_rows(segs, spk)
    w("dubbing_script.xlsx", builders.script_xlsx(rows, tracks))
    w("dubbing_script.csv", builders.script_csv(rows))
    w("dubbing_script.dapt.ttml", builders.dapt(p, segs, spk))
    w("qc_report.xlsx", builders.qc_xlsx(issues))
    w("qc_report.pdf", builders.qc_pdf(p, issues))
    w("project.json", builders.project_json(p, segs, list(spk.values()), tracks))
    for n, k in files.items():
        put_artifact(db, p.id, "qc_export", f"export:{n}", k, "", {"size": st.size(k)})
    p.state = "exported"
    return list(files)


def _workers() -> int:
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def _run_parallel(encodes: list[tuple[str, list[str], int]], prog=None) -> None:
    """Run independent ffmpeg commands a few at a time. The first error is raised after all have stopped, as before."""
    done = 0
    with ThreadPoolExecutor(max_workers=_workers(), thread_name_prefix="export") as pool:
        futs = [pool.submit(ff.ffmpeg, args, timeout=to) for _, args, to in encodes]
        err = None
        for f in futs:
            try:
                f.result()
            except Exception as exc:  # noqa: BLE001
                err = err or exc
            done += 1
            if prog:
                prog(0.15 + 0.5 * done / max(len(futs), 1), "Encoding audio and video")
    if err:
        raise err


def superseded(db: Session, c: Ctx) -> bool:
    """A later line regeneration for this project is already waiting: it will mix and export again, so exporting now
    would be thrown away. Only for draft line jobs (never the full pipeline or a manual export)."""
    from app.models import Job

    me = db.get(Job, c.job_id)
    if not me or me.kind != "regen":
        return False
    later = db.query(Job).filter(Job.project_id == c.project_id, Job.kind == "regen", Job.status == "queued",
                                 Job.created_at > me.created_at, Job.cancel_requested.is_(False)).all()
    return any("qc_export" in ((j.payload or {}).get("only_steps") or []) for j in later)


def h_download(db, c: Ctx) -> str:
    return content_hash("download", c.job_id)


def run_download(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    n = db.query(Artifact).filter(Artifact.project_id == p.id, Artifact.name.like("export:%")).count()
    p.state = "exported" if n else p.state
    return {"files": n}


_ = Path
