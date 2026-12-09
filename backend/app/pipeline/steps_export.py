"""Steps 13-14: postmix QC gate + export, download readiness."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from app.audio import ff
from app.connectors.base import content_hash
from app.exports import builders, subtitles
from app.models import Artifact, Project, QcIssue, Segment, Speaker, Track
from app.pipeline.context import Ctx, Pause, get_artifact, put_artifact
from app.qc import engine
from app.services.common import pkey
from app.services.languages import get_language
from app.storage.local import get_storage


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
    st = get_storage()
    art = get_artifact(db, p.id, "mix")
    mix_info = art.meta
    c.progress(0.05, "Final checks", force=True)
    segs = db.query(Segment).filter_by(project_id=p.id).order_by(Segment.start_ms, Segment.end_ms).all()
    spk = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    tracks = db.query(Track).filter_by(project_id=p.id).order_by(Track.order).all()
    stg = p.settings or {}
    orig_bg = str(st.path(pkey(p.id, "work", "sep", "background.wav")))
    issues = engine.check_segments(db, p, segs, "postmix", stg.get("qc") or {})
    issues += engine.check_mix(p, mix_info, stg.get("qc_profile", "web"), stg.get("custom_profile"), p.duration_ms, orig_bg)
    engine.persist(db, p.id, "postmix", issues, None)
    db.flush()
    if engine.open_blockers(db, p.id) > 0:
        p.state = "qc_blocked"
        raise Pause("QC found blockers. Fix them or ask a coordinator to waive them, then export again.", "qc_blocked")
    export_files(db, p, c)
    return {"exported": True}


def export_files(db: Session, p: Project, c: Ctx | None = None) -> list[str]:
    """Write every deliverable. Also used by the manual 'export now' endpoint after waivers."""
    st = get_storage()
    art = get_artifact(db, p.id, "mix")
    info = art.meta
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
    ff.ffmpeg(["-i", mix, "-c:a", "pcm_s24le", str(d / "dub_audio.wav")])
    ff.ffmpeg(["-i", mix, "-c:a", "libmp3lame", "-q:a", "2", str(d / "dub_audio.mp3")])
    ff.ffmpeg(["-i", mix, "-c:a", "aac", "-b:a", "192k", str(d / "dub_audio.m4a")])
    for n in ("dub_audio.wav", "dub_audio.mp3", "dub_audio.m4a"):
        files[n] = f"{out}/{n}"
    # stems and the music-and-effects bed (all the same length, sample-aligned)
    names = {t.id: t.name for t in tracks}
    for tid, path in info["stems"].items():
        safe = "".join(ch if ch.isalnum() else "_" for ch in names.get(tid, tid))
        ff.ffmpeg(["-i", path, "-c:a", "pcm_s24le", str(d / f"stem_{safe}.wav")])
        files[f"stem_{safe}.wav"] = f"{out}/stem_{safe}.wav"
    for n, key in (("stem_dialogue.wav", "dialogue"), ("music_and_effects_bed.wav", "me_bed"), ("background_ducked.wav", "bed")):
        ff.ffmpeg(["-i", info[key], "-c:a", "pcm_s24le", str(d / n)])
        files[n] = f"{out}/{n}"
    # dubbed video: picture copied, new audio muxed
    media = db.get(__import__("app.models", fromlist=["MediaAsset"]).MediaAsset, p.media_asset_id)
    if (p.settings or {}).get("has_video") and media:
        prog(0.5, "Muxing video")
        off = ["-itsoffset", f"{p.start_offset_ms / 1000:.3f}"] if p.start_offset_ms else []
        ff.ffmpeg(["-i", str(st.path(media.storage_key)), *off, "-i", mix, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                   "-c:a", "aac", "-b:a", "192k", "-shortest", str(d / "dubbed_video.mp4")], timeout=7200)
        files["dubbed_video.mp4"] = f"{out}/dubbed_video.mp4"
    prog(0.7, "Writing subtitles and scripts")
    w(f"subtitles_{p.source_lang}_source.srt", subtitles.to_srt(_cues(segs, "source", p.source_lang, p)).encode("utf-8"))
    w(f"subtitles_{p.source_lang}_source.vtt", subtitles.to_vtt(_cues(segs, "source", p.source_lang, p)).encode("utf-8"))
    dub = _cues(segs, "dub", p.dub_lang, p)
    w(f"subtitles_{p.dub_lang}_dub.srt", subtitles.to_srt(dub).encode("utf-8"))
    w(f"subtitles_{p.dub_lang}_dub.vtt", subtitles.to_vtt(dub).encode("utf-8"))
    for lang in p.subtitle_langs or []:
        if lang in (p.source_lang, p.dub_lang):
            continue
        cs = _cues(segs, "extra", lang, p)
        w(f"subtitles_{lang}.srt", subtitles.to_srt(cs).encode("utf-8"))
        w(f"subtitles_{lang}.vtt", subtitles.to_vtt(cs).encode("utf-8"))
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


def h_download(db, c: Ctx) -> str:
    return content_hash("download", c.job_id)


def run_download(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    n = db.query(Artifact).filter(Artifact.project_id == p.id, Artifact.name.like("export:%")).count()
    p.state = "exported" if n else p.state
    return {"files": n}


_ = Path
