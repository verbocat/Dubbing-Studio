"""Automatic voice casting: give every speaker the best-fitting voice from the catalog.

Inputs per speaker: gender, age group (child / young / adult / senior) and a few tone words, found in step 5 from the
audio. Inputs per voice: the labels the voice service gives it (gender, age, accent, language, style words).
Every candidate gets a score with a plain-language reason for each part, so the choice can be explained and changed.
"""
from __future__ import annotations

import logging
import re

from sqlalchemy.orm import Session

from app.connectors.base import PermanentError, TransientError
from app.models import Project, Segment, Speaker, Voice
from app.services import voices as vsvc

log = logging.getLogger("voice_match")

AGE_RANK = {"child": 0, "kid": 0, "teen": 1, "young": 1, "youth": 1, "adult": 2, "middle_aged": 2, "middle-aged": 2, "middle aged": 2,
            "senior": 3, "old": 3, "elderly": 3}
CHILD_WORDS = {"child", "childlike", "kid", "boy", "girl", "boyish", "girlish", "cartoon", "animated", "youthful", "playful", "cute",
               "quirky", "bubbly", "teen", "young", "youth"}
# words that describe a grown-up, serious voice: wrong for a child or a young speaker
MATURE_WORDS = {"mature", "wise", "deep", "authoritative", "resonant", "husky", "gravelly", "broadcaster", "reassuring", "educator",
                "knowledgeable", "professional", "velvety", "formal", "commanding", "narrator", "documentary"}
TONE_GROUPS = [
    {"warm", "welcoming", "friendly", "kind", "gentle", "soft", "caring", "pleasant"},
    {"energetic", "excited", "upbeat", "lively", "cheerful", "enthusiastic", "enthusiast", "playful", "bright", "happy", "joyful", "quirky", "fun"},
    {"calm", "soothing", "relaxed", "peaceful", "steady", "smooth"},
    {"serious", "authoritative", "firm", "deep", "confident", "strong", "commanding", "formal"},
    CHILD_WORDS,
    {"narrator", "narration", "storytelling", "documentary", "story"},
    {"sad", "somber", "melancholic", "emotional"},
    {"angry", "intense", "aggressive", "harsh", "gravelly", "raspy"},
]
INDIAN_LANGS = {"hi", "bn", "ta", "te", "mr", "gu", "kn", "ml", "pa", "ur", "or", "as"}
GENDERS = {"male", "female"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", (text or "").lower().replace("_", " ")))


def _age_rank(age: str) -> int | None:
    a = (age or "").strip().lower()
    return AGE_RANK.get(a) if a in AGE_RANK else next((r for k, r in AGE_RANK.items() if k in a), None)


def voice_text(v: Voice) -> str:
    caps = v.caps or {}
    return " ".join([v.name, v.accent, v.age, str(caps.get("style", "")), " ".join(v.tags or []), v.notes or ""])


def score(v: Voice, *, gender: str, age: str, tone: str, lang: str, taken: set[str]) -> tuple[float, list[str]]:
    pts, why = 0.0, []
    g = (gender or "").lower()
    if g in GENDERS:
        if v.gender == g:
            pts += 50
            why.append(f"{g} voice")
        elif v.gender in GENDERS:
            pts -= 100
            why.append(f"wrong gender ({v.gender})")
    text_words = _words(voice_text(v))
    want, have = _age_rank(age), _age_rank(v.age)
    if want is not None:
        if want == 0:  # a child is rare in a voice library: reward anything that sounds young or says so
            if text_words & CHILD_WORDS:
                pts += 30
                why.append("sounds childlike")
            if text_words & MATURE_WORDS:
                pts -= 45
                why.append("sounds too grown-up")
            if have is not None:
                pts -= 12 * abs(have - 1)
        elif have is not None:
            d = abs(want - have)
            pts += 20 - 12 * d
            why.append("matching age" if d == 0 else "close in age" if d == 1 else "different age")
            if want == 1 and text_words & MATURE_WORDS:
                pts -= 15
    langs = [x.lower() for x in (v.languages or [])]
    if langs:
        if lang in langs:
            pts += 25
            why.append(f"speaks {lang}")
            if lang != "en" and set(langs) == {lang}:  # made for this language, not an English voice that can also manage it
                pts += 35
                why.append(f"native {lang} voice")
        else:
            pts -= 5  # the label lists verified languages only; multilingual models speak more
    if lang in INDIAN_LANGS and "indian" in (v.accent or "").lower():
        pts += 15
        why.append("Indian accent")
    tw = _words(tone)
    hits = [grp for grp in TONE_GROUPS if tw & grp and text_words & grp]
    if hits:
        pts += 10 * min(len(hits), 3)
        why.append("tone fits (" + ", ".join(sorted((tw & hits[0]) | (text_words & hits[0]))[:3]) + ")")
    if v.id in taken:
        pts -= 80
        why.append("already used by another speaker")
    if v.source == "clone":
        pts -= 20
    return pts, why


def candidates(db: Session, *, include_library: bool) -> list[Voice]:
    return [v for v in db.query(Voice).all() if vsvc.usable(v) and v.source != "clone" and (include_library or v.in_account)]


def pick(cands: list[Voice], spk: Speaker, lang: str, taken: set[str]) -> tuple[Voice, float, list[str]] | None:
    best = None
    for v in sorted(cands, key=lambda x: (x.name, x.id)):
        pts, why = score(v, gender=spk.gender, age=spk.age, tone=spk.notes, lang=lang, taken=taken)
        if best is None or pts > best[1]:
            best = (v, pts, why)
    return best


def wants_library(p: Project) -> bool:
    """For a language other than English the account's own voices are mostly English speakers: search the provider's library too."""
    return p.dub_lang != "en" and vsvc.active_provider() == "elevenlabs" and (p.settings or {}).get("library_voices", True)


def search_library(db: Session, p: Project, speakers: list[Speaker]) -> int:
    """Look in the provider's voice library for voices that speak the project's language natively, one search per kind of speaker.
    Nothing is added to the account here. Never raises: if the library cannot be searched (plan, network) the account's voices are used."""
    seen: set[tuple] = set()
    found = 0
    for s in speakers or [None]:
        flt: dict = {"library": True}
        if s is not None and s.gender in GENDERS:
            flt["gender"] = s.gender
        key = (flt.get("gender"),)  # age is scored locally (the service's age words are not relied on)
        if key in seen:
            continue
        seen.add(key)
        try:
            found += len(vsvc.sync_catalog(db, p.dub_lang, flt))
        except (PermanentError, TransientError) as exc:
            log.warning("voice library search skipped: %s", exc)
            break
    db.flush()
    return found


def auto_assign(db: Session, p: Project, speakers: list[Speaker], *, include_library: bool = False, only_missing: bool = False,
                reset_lines: bool = False, dry_run: bool = False) -> list[dict]:
    """Cast all given speakers together so no two of them end up with the same voice. Speakers whose voice is locked keep it.
    A library voice is added to the account only when it is really chosen; if the account refuses it (plan, slots) the next best is used."""
    cands = candidates(db, include_library=include_library)
    everyone = db.query(Speaker).filter_by(project_id=p.id).all()
    todo = []
    for s in speakers:
        cur = db.get(Voice, s.voice_id) if s.voice_id else None
        if s.voice_locked or (only_missing and cur and vsvc.usable(cur)):
            continue
        todo.append(s)
    taken = {s.voice_id for s in everyone if s.voice_id and s not in todo}
    lines = {s.id: db.query(Segment).filter_by(speaker_id=s.id).count() for s in todo}
    out: list[dict] = []
    for s in sorted(todo, key=lambda x: -lines[x.id]):  # the speaker with the most lines chooses first
        notes: list[str] = []
        while True:
            got = pick(cands, s, p.dub_lang, taken)
            if not got:
                break
            if dry_run or got[0].in_account:
                break
            try:
                vsvc.ensure_in_account(db, got[0])
                notes.append("added to your voice account")
                break
            except (PermanentError, TransientError) as exc:
                log.warning("could not add voice %s to the account: %s", got[0].name, exc)
                cands = [c for c in cands if c.id != got[0].id]
        if not got:
            out.append({"id": s.id, "name": s.name, "voice": None, "reasons": ["no usable voice found"], "changed": False})
            continue
        v, pts, why = got
        why = why + notes
        taken.add(v.id)
        changed = s.voice_id != v.id
        out.append({"id": s.id, "name": s.name, "gender": s.gender, "age": s.age, "tone": s.notes, "voice": {"id": v.id, "name": v.name},
                    "score": round(pts, 1), "reasons": why, "changed": changed, "in_account": v.in_account})
        if dry_run:
            continue
        s.voice_id = v.id
        s.settings = {**(s.settings or {}), "voice_match": {"auto": True, "score": round(pts, 1), "reasons": why, "voice": v.name}}
        q = db.query(Segment).filter_by(speaker_id=s.id)
        if reset_lines:  # lines that were given their own voice use the speaker's voice again
            q.filter(Segment.voice_override_id.isnot(None), Segment.voice_override_id != v.id).update({"voice_override_id": None, "audio_stale": True})
            q.filter(Segment.voice_override_id == v.id).update({"voice_override_id": None})
        if changed:
            q.filter(Segment.voice_override_id.is_(None)).update({"audio_stale": True})
    return out
