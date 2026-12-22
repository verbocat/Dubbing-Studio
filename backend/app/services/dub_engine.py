"""Studio side of Centroid's dubbing engine: build the context pack for the whole script, call the engine once, and
apply what came back. OFF unless switched on; every failure means "use the normal route" for the affected lines.

Switch: env DUB_ENGINE=centroid_dub for all projects, or a project's settings.dub_engine = "centroid_dub" (one test
project first). settings.dub_engine = "off" turns it off for a project even when the env switch is on.
Optional project settings: settings.relationships = [{speaker, addressee, register, address_form}] (speaker ids),
settings.idioms = [{source, target}], settings.allow_fillers (default true).
"""
from __future__ import annotations

import logging
import os
from typing import Any

from app.models import Project, Segment, Speaker

log = logging.getLogger("pipeline")

ENGINE = "centroid_dub"
PAUSE_MS = 350  # a gap between words at least this long is a pause the dub line should keep


def wanted(p: Project) -> bool:
    choice = ((p.settings or {}).get("dub_engine") or os.environ.get("DUB_ENGINE") or "off").strip().lower()
    return choice == ENGINE


def connector():
    from app.connectors.real.centroid_dub import CentroidDubEngine
    return CentroidDubEngine()


def _pauses(s: Segment) -> list[dict]:
    out = []
    ws = sorted((w for w in (s.words or []) if isinstance(w, dict) and "start_ms" in w), key=lambda w: w["start_ms"])
    for a, b in zip(ws, ws[1:]):
        gap = int(b["start_ms"]) - int(a["end_ms"])
        if gap >= PAUSE_MS:
            out.append({"at": round(max(0, int(a["end_ms"]) - s.start_ms) / 1000, 2), "dur": round(gap / 1000, 2)})
    return out


def _speaker(sp: Speaker) -> dict:
    prof = (sp.settings or {}).get("profile") or {}
    role = ", ".join(x for x in (prof.get("role"), prof.get("profession")) if x)
    return {"id": sp.id, "name": sp.name or sp.label, "gender": sp.gender or "", "age": sp.age or "",
            "role": role[:200], "personality": (sp.notes or "")[:500], "speech_style": (prof.get("voice_style") or "")[:500]}


def build_request(p: Project, segs: list[Segment], todo: list[Segment], spk: dict[str, Speaker],
                  rates: dict[str, float] | None = None) -> dict:
    """rates: line id -> the speaking speed of that line's voice in spoken syllables per second. Without it the engine
    sizes every line for natural human speech, which TTS voices say far slower, so lines come out too long."""
    st = p.settings or {}
    rates = rates or {}
    cp = st.get("content_profile") or {}
    want = {s.id for s in todo}
    lines = []
    for s in segs:
        if not (s.text or "").strip():
            continue
        line: dict[str, Any] = {"id": s.id, "text": s.text, "start": s.start_ms / 1000, "end": s.end_ms / 1000,
                                "speaker": s.speaker_id or "", "translate": s.id in want}
        emo = (s.delivery or {}).get("emotion")
        if emo and emo != "neutral":
            line["emotion"] = emo
        pauses = _pauses(s)
        if pauses:
            line["pauses"] = pauses
        r = rates.get(s.id)
        if r:
            line["syllables_per_sec"] = round(max(1.0, min(15.0, r)), 2)
        if s.id not in want and s.translation:
            line["current_translation"] = s.translation
        lines.append(line)
    gl = []
    for g in p.glossary or []:
        src = (g.get("src") or g.get("source") or "").strip()
        dst = (g.get("dst") or g.get("target") or "").strip()
        if src:
            gl.append({"source": src, "target": dst or None, "do_not_translate": bool(g.get("dnt") or g.get("do_not_translate"))})
    return {
        "request_id": p.id[:64], "source_lang": p.source_lang, "target_lang": p.dub_lang,
        "production": {"title": p.name or "", "content_type": cp.get("content_type", ""), "genre": cp.get("genre", ""),
                       "audience": cp.get("audience", ""), "tone": cp.get("tone", ""), "summary": cp.get("summary", ""),
                       "english_usage": st.get("english_usage", "natural")},
        "speakers": [_speaker(sp) for sp in spk.values()],
        "relationships": [r for r in st.get("relationships") or [] if isinstance(r, dict) and r.get("register")],
        "idioms": [i for i in st.get("idioms") or [] if isinstance(i, dict) and i.get("source") and i.get("target")],
        "lines": lines, "glossary": gl,
        "options": {"allow_fillers": st.get("allow_fillers", True) is not False},
    }


def apply(todo: list[Segment], reply: dict) -> list[Segment]:
    """Write the engine's lines into the segments. Returns the segments it could NOT write (for the normal route)."""
    got = {str(l.get("id")): l for l in reply.get("lines") or [] if isinstance(l, dict)}
    left = []
    for s in todo:
        l = got.get(s.id)
        text = " ".join(str((l or {}).get("text") or "").split())
        if not l or l.get("status") != "ok" or not text:
            left.append(s)
            continue
        s.translation = text
        s.status = "translated"
        s.fit = {**(s.fit or {}), "adapt": {
            "engine": reply.get("engine_version", ENGINE), "register": l.get("register", ""),
            "alternates": [a.get("text", "") for a in l.get("alternates") or []][:3],
            "notes": (l.get("notes") or [])[:5], "warnings": (l.get("warnings") or [])[:5],
            "syllables": (l.get("fit") or {}).get("syllables"), "target_syllables": (l.get("fit") or {}).get("target_syllables"),
            "confidence": l.get("confidence"), "needs_review": bool(l.get("needs_review"))}}
    return left
