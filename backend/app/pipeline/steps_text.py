"""Steps 7-9: translate (+7b delivery), timing fit (text stage), review gate."""
from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from app.audio import ff
from app.connectors import registry
from app.connectors.base import (
    CueIn,
    PermanentError,
    SpeakerProfile,
    TransientError,
    content_hash,
    run_connector,
)
from app.core.text import strip_tags
from app.models import Project, Segment, Speaker, Voice
from app.pipeline import timing
from app.pipeline.context import Ctx, Pause
from app.pipeline.steps_media import work
from app.services import delivery as dsvc
from app.services import tts as tsvc
from app.services.languages import get_language
from app.services.status import transition
from app.storage.local import get_storage

log = logging.getLogger("pipeline")

BATCH = 40


def _segs(db: Session, pid: str) -> list[Segment]:
    return db.query(Segment).filter_by(project_id=pid).order_by(Segment.start_ms, Segment.end_ms).all()


def h_translate(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    tr = registry.get("translation")
    texts = [(s.id, s.text, s.translation if s.revision > 1 else "") for s in _segs(db, p.id)]
    who = sorted((x.id, x.gender or "", x.age or "") for x in db.query(Speaker).filter_by(project_id=p.id))
    return content_hash("translate", c.chain, texts, p.dub_lang, p.subtitle_langs, p.glossary, tr.name, p.mode,
                        registry.get("llm").name, _natural(p), "adapt1", who)


def _natural(p: Project) -> bool:
    return (p.settings or {}).get("natural_adaptation", True) is not False


def _adapt(db: Session, c: Ctx, p: Project, llm, segs: list[Segment], todo: list[Segment], spk: dict, L) -> int:
    """Rewrite the literal translations so they sound like real speech. The whole conversation goes in, in order, so replies
    fit questions and names stay the same. A failure here is never fatal: the literal translation stays."""
    done = {s.id for s in todo}
    n = 0
    for i in range(0, len(segs), BATCH * 2):
        c.check()
        chunk = [s for s in segs[i:i + BATCH * 2] if s.id in done and s.translation.strip()]
        if not chunk:
            continue
        lines = []
        for s in chunk:
            sp = spk.get(s.speaker_id)
            lines.append({"id": s.id, "speaker": (sp.name or sp.label) if sp else "", "gender": (sp.gender if sp else "") or "",
                          "age": (sp.age if sp else "") or "", "feeling": (sp.notes if sp else "") or "",
                          "original": s.text, "literal": s.translation, "max_chars": timing.budget_chars(s.dur_ms, L.cps)})
        try:
            got = run_connector(llm, "adapt_dialogue", lambda: llm.adapt_dialogue(lines, p.source_lang, p.dub_lang, p.glossary or []),
                                cache_key=content_hash("adapt1", c.chain, llm.name, lines, p.dub_lang),
                                units=1, project_id=p.id, job_id=c.job_id,  # the AI helper is priced per call, not per character
                                encode=lambda r: json.dumps(r, ensure_ascii=False).encode(), decode=lambda b: json.loads(b.decode()))
        except (TransientError, PermanentError, ValueError) as exc:
            log.warning("natural rewrite skipped: %s: %s", type(exc).__name__, exc)
            continue
        for s in chunk:
            new = (got.get(s.id) or "").strip()
            if new and new != s.translation:
                s.translation = new
                n += 1
    return n


def run_translate(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    segs = [s for s in _segs(db, p.id) if s.kind != "effort_non_speech"]
    tr = registry.get("translation")
    llm = registry.get("llm")
    L = get_language(p.dub_lang)
    ai_draft = p.mode != "full_linguist" or c.payload.get("ai_draft")
    todo = [s for s in segs if (not s.translation) and ai_draft]
    spk = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    for i in range(0, len(todo), BATCH):
        c.check()
        chunk = todo[i:i + BATCH]
        cues = []
        for s in chunk:
            k = segs.index(s)
            sp = spk.get(s.speaker_id)
            cues.append(CueIn(id=s.id, text=s.text, max_chars=timing.budget_chars(s.dur_ms, L.cps),
                              start_ms=s.start_ms, end_ms=s.end_ms, speaker=(sp.name or sp.label) if sp else "",
                              speaker_gender=(sp.gender if sp else "") or "",
                              context_before=[x.text for x in segs[max(0, k - 2):k]], context_after=[x.text for x in segs[k + 1:k + 3]]))
        out = run_connector(tr, "translate", lambda: tr.translate(cues, p.source_lang, p.dub_lang, p.glossary or []),
                            cache_key=content_hash(c.chain, tr.name, [x.model_dump() for x in cues], p.dub_lang),
                            units=sum(len(x.text) for x in cues), project_id=p.id, job_id=c.job_id,
                            encode=lambda r: "\u0000".join(r).encode(), decode=lambda b: b.decode().split("\u0000"))
        for s, t in zip(chunk, out):
            s.translation = t.strip()
            if s.translation:
                s.status = "translated"
            else:
                s.status, s.status_reason = "needs_review", "translation came back empty"
        c.progress(0.5 * (i + len(chunk)) / max(len(todo), 1), "Translating")
    adapted = _adapt(db, c, p, llm, segs, todo, spk, L) if todo and _natural(p) else 0
    for sp in spk.values():  # remember who the lines were written for: a later change of gender shows "translate again"
        if any(s.speaker_id == sp.id for s in todo):
            sp.settings = {**(sp.settings or {}), "translated_with": {"gender": sp.gender or "", "age": sp.age or ""}}
    # extra subtitle languages (text only)
    for lang in p.subtitle_langs or []:
        if lang == p.dub_lang:
            continue
        for i in range(0, len(segs), BATCH):
            chunk = segs[i:i + BATCH]
            cues = [CueIn(id=s.id, text=s.text) for s in chunk]
            out = run_connector(tr, "translate", lambda: tr.translate(cues, p.source_lang, lang, p.glossary or []),
                                cache_key=content_hash(c.chain, tr.name, [x.model_dump() for x in cues], lang),
                                units=sum(len(x.text) for x in cues), project_id=p.id, job_id=c.job_id,
                                encode=lambda r: "\u0000".join(r).encode(), decode=lambda b: b.decode().split("\u0000"))
            for s, t in zip(chunk, out):
                s.extra_translations = {**(s.extra_translations or {}), lang: t.strip()}
    # 7b: delivery and emotion analysis (suggestion only; human edits are never overwritten)
    db.flush()
    st = get_storage()
    for k, s in enumerate(segs):
        c.check()
        if s.delivery and s.delivery.get("source") == "human":
            continue
        sp = spk.get(s.speaker_id)
        audio = None
        if llm.name != "fake":
            audio = str(st.ensure_parent(work(p.id, f"slice_{s.id}.wav")))
            ff.ffmpeg(["-i", str(st.path(work(p.id, "sep/vocals.wav"))), "-ss", f"{s.start_ms / 1000:.3f}", "-t", f"{s.dur_ms / 1000:.3f}", audio])
        ctx_lines = [x.text for x in segs[max(0, k - 2):k + 3] if x.id != s.id]
        prof = SpeakerProfile(gender=sp.gender, age=sp.age, tone=sp.notes) if sp else None
        try:
            d = run_connector(llm, "analyze_delivery", lambda: llm.analyze_delivery(audio, s.text, s.translation, ctx_lines, prof),
                              cache_key=content_hash(c.chain, llm.name, s.text, s.translation),
                              units=1, project_id=p.id, job_id=c.job_id,
                              encode=lambda r: r.model_dump_json().encode(), decode=lambda b: __import__("app.connectors.base", fromlist=["Delivery"]).Delivery.model_validate_json(b))
        except (PermanentError, TransientError) as exc:  # a delivery suggestion must never stop the dub
            log.warning("delivery analysis skipped for line %s: %s", s.id, exc)
            continue
        s.delivery = dsvc.clean(d.model_dump(), "ai")
        if k % 5 == 0:
            c.progress(0.5 + 0.5 * k / max(len(segs), 1), "Analysing delivery")
    return {"translated": len(todo), "made_natural": adapted}


def h_fit_text(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    return content_hash("fit_text", c.chain, [(s.id, s.translation, s.revision) for s in _segs(db, p.id)],
                        [(v.id, v.cps) for v in db.query(Voice).all()] if False else None)


def run_fit_text(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    llm = registry.get("llm")
    spks = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    flagged = 0
    for s in _segs(db, p.id):
        c.check()
        if s.kind != "dialogue" or not s.translation:
            continue
        v = tsvc.voice_for(db, s, spks.get(s.speaker_id))
        cps = tsvc.cps_for(v, p.dub_lang)
        est = timing.estimate_ms(s.translation, cps)
        s.fit = {**(s.fit or {}), "est_ms": est}
        tries = 0
        limit = timing.TEMPO_TTS_CAP * timing.TEMPO_FX_CAP
        while est > s.dur_ms * limit and tries < 3:
            tries += 1
            budget = timing.budget_chars(s.dur_ms, cps)
            try:
                opts = run_connector(llm, "shorten", lambda: llm.shorten(s.translation, budget, p.dub_lang, "shorten", spks[s.speaker_id].notes if s.speaker_id in spks else "",
                                                                          None, p.glossary, 1),
                                     units=1, project_id=p.id, job_id=c.job_id)
            except (TransientError, PermanentError, ValueError) as exc:
                # shortening is a nicety: with the AI service down (for example out of credit) the line keeps its text and is flagged below
                log.warning("shortening skipped: %s: %s", type(exc).__name__, str(exc)[:160])
                break
            if opts and strip_tags(opts[0]) and len(opts[0]) < len(s.translation):
                s.translation = opts[0]
                est = timing.estimate_ms(s.translation, cps)
                s.fit["est_ms"] = est
                s.revision += 1
            else:
                break
        if est > s.dur_ms * limit:
            s.status, s.status_reason = "needs_review", f"text too long for the slot (est. {est} ms vs {s.dur_ms} ms)"
            flagged += 1
    return {"flagged": flagged}


def h_review(db, c: Ctx) -> str:
    return content_hash("review", c.chain, c.job_id)  # always runs


def run_review(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    segs = _segs(db, p.id)
    stop = bool((p.settings or {}).get("stop_on_needs_review"))
    if p.mode == "ai_only":
        for s in segs:
            if s.kind != "effort_non_speech" and s.status == "translated":
                transition(s, "approved", "system", "auto-approved (AI only)")
        if stop and any(s.status == "needs_review" for s in segs):
            raise Pause("Some lines need review before rendering.", "in_review")
        return {"mode": "ai_only"}
    if p.mode == "ai_plus_linguist":
        from app.pipeline import steps_audio

        # draft render first so linguists can listen to every line
        steps_audio.run_voice(db, c, draft=True)
        steps_audio.run_fit_audio(db, c, draft=True)
        for s in segs:
            if s.status == "translated":
                transition(s, "in_review", "system")
    raise Pause("Waiting for linguist review and coordinator sign-off.", "in_review")
