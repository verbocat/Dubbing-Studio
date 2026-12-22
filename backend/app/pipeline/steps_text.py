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
from app.services import dub_engine
from app.services import tts as tsvc
from app.services.languages import get_language
from app.services.status import transition
from app.storage.local import get_storage

log = logging.getLogger("pipeline")

BATCH = 40
DELIVERY_WORKERS, DELIVERY_BATCH = 4, 16


def _segs(db: Session, pid: str) -> list[Segment]:
    return db.query(Segment).filter_by(project_id=pid).order_by(Segment.start_ms, Segment.end_ms).all()


def h_translate(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    tr = registry.get("translation")
    texts = [(s.id, s.text, s.translation if s.revision > 1 else "") for s in _segs(db, p.id)]
    who = sorted((x.id, x.gender or "", x.age or "") for x in db.query(Speaker).filter_by(project_id=p.id))
    return content_hash("translate", c.chain, texts, p.dub_lang, p.subtitle_langs, p.glossary, tr.name, p.mode,
                        registry.get("llm").name, _natural(p), "adapt1", who,
                        *([dub_engine.ENGINE] if dub_engine.wanted(p) else []))  # off: the same hash as before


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


def _voice_rates(db: Session, p: Project, segs: list[Segment], spk: dict) -> dict[str, float]:
    """Each line's voice speed in spoken syllables per second, so the engine writes lines the voice can say in the slot."""
    out, seen = {}, {}
    for s in segs:
        v = tsvc.voice_for(db, s, spk.get(s.speaker_id))
        if v is None:
            continue
        if v.id not in seen:
            seen[v.id] = tsvc.sps_for(v, p.dub_lang)
        out[s.id] = seen[v.id]
    return out


def _engine_translate(c: Ctx, p: Project, segs: list[Segment], todo: list[Segment], spk: dict, rates: dict | None = None) -> list[Segment]:
    """Centroid's dubbing engine writes the whole dub script in one request (story, who speaks to whom, idioms,
    syllable budgets). Lines it could not write, or everything when it is off, busy or failing, go the normal way."""
    eng = dub_engine.connector()
    try:
        body = dub_engine.build_request(p, segs, todo, spk, rates)
        reply = run_connector(eng, "adapt", lambda: eng.adapt(body), cache_key=content_hash("dub_adapt", c.chain, body),
                              units=1, project_id=p.id, job_id=c.job_id, retries=1,
                              encode=lambda r: json.dumps(r, ensure_ascii=False).encode(), decode=lambda b: json.loads(b.decode()))
    except Exception as exc:  # never fatal: today's route takes over
        log.warning("dubbing engine not used, normal route instead: %s: %s", type(exc).__name__, str(exc)[:200])
        return todo
    left = dub_engine.apply(todo, reply)
    log.info("dubbing engine wrote %d of %d lines (%s)", len(todo) - len(left), len(todo), (reply.get("usage") or {}).get("cost_usd_estimate"))
    c.progress(0.5 * (len(todo) - len(left)) / max(len(todo), 1), "Writing the dub script")
    return left


def translate_subtitles(p: Project, segs: list[Segment], lang: str, chain: str, job_id: str | None = None) -> int:
    """Subtitle text in one more language, translated from the original lines (not from the dub). Stored per line in
    extra_translations[lang]. The source and dub languages need no work: their subtitles come from the lines themselves."""
    if not lang or lang in (p.source_lang, p.dub_lang):
        return 0
    tr = registry.get("translation")
    n = 0
    segs = [s for s in segs if s.kind != "effort_non_speech" and (s.text or "").strip()]
    for i in range(0, len(segs), BATCH):
        chunk = segs[i:i + BATCH]
        cues = [CueIn(id=s.id, text=s.text) for s in chunk]
        out = run_connector(tr, "translate", lambda: tr.translate(cues, p.source_lang, lang, p.glossary or []),
                            cache_key=content_hash(chain, tr.name, [x.model_dump() for x in cues], lang),
                            units=sum(len(x.text) for x in cues), project_id=p.id, job_id=job_id,
                            encode=lambda r: "\u0000".join(r).encode(), decode=lambda b: b.decode().split("\u0000"))
        for s, t in zip(chunk, out):
            s.extra_translations = {**(s.extra_translations or {}), lang: t.strip()}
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
    all_todo = todo
    if todo and dub_engine.wanted(p):
        todo = _engine_translate(c, p, segs, todo, spk, _voice_rates(db, p, segs, spk))  # what is left goes the normal way below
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
        if any(s.speaker_id == sp.id for s in all_todo):
            sp.settings = {**(sp.settings or {}), "translated_with": {"gender": sp.gender or "", "age": sp.age or ""}}
    # extra subtitle languages (text only)
    for lang in p.subtitle_langs or []:
        c.check()
        translate_subtitles(p, segs, lang, c.chain, c.job_id)
    # 7b: delivery and emotion analysis (suggestion only; human edits are never overwritten)
    db.flush()
    st = get_storage()
    from app.connectors.base import Delivery, run_parallel

    # the lines are judged four at a time (before: one after another, 89 calls = 4 minutes). Each call gets exactly the
    # same inputs as before; only the waiting is shared. The ORM objects stay in this thread: workers get plain values.
    work_items = []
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
        work_items.append((s, audio, s.text, s.translation, ctx_lines, prof))

    def _delivery_of(it):
        _s, audio, text, trans, ctx_lines, prof = it
        return run_connector(llm, "analyze_delivery", lambda: llm.analyze_delivery(audio, text, trans, ctx_lines, prof),
                             cache_key=content_hash(c.chain, llm.name, text, trans), units=1, project_id=p.id, job_id=c.job_id,
                             encode=lambda r: r.model_dump_json().encode(), decode=lambda b: Delivery.model_validate_json(b))

    for i in range(0, len(work_items), DELIVERY_BATCH):
        c.check()
        chunk = work_items[i:i + DELIVERY_BATCH]
        for it, (d, err) in zip(chunk, run_parallel(_delivery_of, chunk, max_workers=DELIVERY_WORKERS)):
            if err is None:
                it[0].delivery = dsvc.clean(d.model_dump(), "ai")
            elif isinstance(err, (PermanentError, TransientError)):  # a delivery suggestion must never stop the dub
                log.warning("delivery analysis skipped for line %s: %s", it[0].id, err)
            else:
                raise err
        c.progress(0.5 + 0.5 * (i + len(chunk)) / max(len(work_items), 1), "Analysing delivery")
    return {"translated": len(all_todo), "made_natural": adapted, "dub_engine": len(all_todo) - len(todo)}


def h_fit_text(db, c: Ctx) -> str:
    p = db.get(Project, c.project_id)
    return content_hash("fit_text", c.chain, [(s.id, s.translation, s.revision) for s in _segs(db, p.id)],
                        [(v.id, v.cps) for v in db.query(Voice).all()] if False else None)


KEEP_AT_LEAST = 0.6  # a shortened line keeps at least 60 % of its length; shorter loses meaning


def shorter_line(p: Project, s: Segment, segs: list[Segment], llm, budget_chars: int, tone: str, job_id: str | None) -> str | None:
    """A shorter dub line that still MEANS the original, or None. First the engine's own reviewed alternates (free,
    already judged for meaning); then one AI call that sees the original line and its neighbours, asked for 3 options,
    keeping the longest one that fits: the more of the line survives, the less meaning is lost and the better it fills
    the slot. Before this, the AI never saw the original and was called up to 3 times in a row on its own output, which
    turned "Today we shall learn the basics of letter writing" into "Sit quietly! Learn letter writing!"."""
    cur = strip_tags(s.translation or "")
    room = int(budget_chars * 1.08)
    keep = int(len(cur) * KEEP_AT_LEAST)
    if room < keep:
        return None  # cutting this much would cut the meaning: the line is flagged for a person instead
    alts = [a for a in ((s.fit or {}).get("adapt") or {}).get("alternates") or [] if a and keep <= len(strip_tags(a)) < len(cur)]
    fits = [a for a in alts if len(strip_tags(a)) <= room]
    if fits:
        return max(fits, key=lambda a: len(strip_tags(a)))
    k = next((i for i, x in enumerate(segs) if x.id == s.id), 0)
    around = [x.text for x in segs[max(0, k - 2):k + 3] if x.id != s.id and (x.text or "").strip()]
    try:
        opts = run_connector(llm, "shorten", lambda: llm.shorten(s.translation, budget_chars, p.dub_lang, "shorten", tone, around,
                                                                  p.glossary, 3, source=s.text or ""),
                             units=1, project_id=p.id, job_id=job_id)
    except (TransientError, PermanentError, ValueError) as exc:
        # shortening is a nicety: with the AI service down (for example out of credit) the line keeps its text and is flagged
        log.warning("shortening skipped: %s: %s", type(exc).__name__, str(exc)[:160])
        return None
    opts = [o for o in opts or [] if strip_tags(o).strip() and keep <= len(strip_tags(o)) < len(cur)]
    if not opts:
        return None
    fits = [o for o in opts if len(strip_tags(o)) <= room]
    return max(fits, key=lambda o: len(strip_tags(o))) if fits else min(opts, key=lambda o: len(strip_tags(o)))


def longer_line(p: Project, s: Segment, segs: list[Segment], llm, target_chars: int, max_chars: int, tone: str,
                job_id: str | None) -> str | None:
    """A fuller dub line that still means exactly the original, or None. For a line whose voice ends clearly before the
    actor's mouth stops even at the slowest natural pace (Breaking Bad, "It's your meeting. Why don't you start talking
    and tell me what you want?" -> "मीटिंग तुम्हारी है, बोलो क्या चाहते हो?": 2.4 s of voice for 4.5 s of speech).
    Such lines are nearly always a compressed translation: the fuller wording puts back what was dropped. First the
    engine's own alternates (free, already judged), then one AI call that sees the original and is told to translate
    MORE COMPLETELY, never to pad with new content. The option closest to the target length (never over max) wins."""
    cur = strip_tags(s.translation or "")
    if not cur or target_chars <= len(cur):
        return None
    need = len(cur) + max(3, int((target_chars - len(cur)) * 0.4))  # worth a new voice take only if clearly longer

    def best(opts: list[str]) -> str | None:
        ok = [o for o in opts if o and need <= len(strip_tags(o)) <= max_chars]
        return min(ok, key=lambda o: abs(len(strip_tags(o)) - target_chars)) if ok else None

    alts = [strip_tags(a).strip() for a in ((s.fit or {}).get("adapt") or {}).get("alternates") or [] if a]
    got = best(alts)
    if got:
        return got
    k = next((i for i, x in enumerate(segs) if x.id == s.id), 0)
    around = [x.text for x in segs[max(0, k - 2):k + 3] if x.id != s.id and (x.text or "").strip()]
    try:
        opts = run_connector(llm, "shorten", lambda: llm.shorten(s.translation, target_chars, p.dub_lang, "lengthen", tone, around,
                                                                  p.glossary, 3, source=s.text or ""),
                             units=1, project_id=p.id, job_id=job_id)
    except (TransientError, PermanentError, ValueError) as exc:
        log.warning("lengthening skipped: %s: %s", type(exc).__name__, str(exc)[:160])
        return None
    return best([strip_tags(o).strip() for o in opts or []])


def run_fit_text(db: Session, c: Ctx) -> dict:
    p = db.get(Project, c.project_id)
    llm = registry.get("llm")
    spks = {s.id: s for s in db.query(Speaker).filter_by(project_id=p.id)}
    flagged = 0
    segs = _segs(db, p.id)
    limit = timing.TEMPO_TTS_CAP * timing.TEMPO_FX_CAP
    for s in segs:
        c.check()
        if s.kind != "dialogue" or not s.translation:
            continue
        v = tsvc.voice_for(db, s, spks.get(s.speaker_id))
        cps = tsvc.cps_for(v, p.dub_lang)
        est = timing.estimate_ms(s.translation, cps)
        fit = {**(s.fit or {}), "est_ms": est}
        if est > s.dur_ms * limit:
            # aim for what the voice can say at a light speed-up (the audio step does the rest), not for the bare slot:
            # aiming lower cut lines to half their meaning and left the mouth moving after the dub had ended
            new = shorter_line(p, s, segs, llm, timing.budget_chars(int(s.dur_ms * timing.TEMPO_FX_CAP), cps),
                               spks[s.speaker_id].notes if s.speaker_id in spks else "", c.job_id)
            if new:
                fit.setdefault("shortened_from", s.translation)
                s.translation = new
                est = timing.estimate_ms(s.translation, cps)
                fit["est_ms"] = est
                s.revision += 1
        s.fit = fit  # a new dict: changes inside the old one were not saved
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
