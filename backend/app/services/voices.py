"""Voice catalog cache, suggestion, assignment, clone sample selection."""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.connectors import registry
from app.connectors.base import VoiceInfo, run_connector
from app.core.errors import ApiError
from app.models import Segment, Speaker, Voice, VoiceLibraryItem
from app.models.core import now


def upsert(db: Session, vi: VoiceInfo, *, in_account: bool = True, source: str = "library", owner: str | None = None) -> Voice:
    v = db.query(Voice).filter_by(provider=vi.provider, provider_voice_id=vi.provider_voice_id).one_or_none()
    if not v and "/" in vi.provider_voice_id:  # a library voice that was already added now lives in the account under its own id
        added = db.query(Voice).filter_by(provider=vi.provider, provider_voice_id=vi.provider_voice_id.split("/", 1)[1], in_account=True).one_or_none()
        if added:
            return added
    if not v:
        v = Voice(provider=vi.provider, provider_voice_id=vi.provider_voice_id, name=vi.name, source=source)
        db.add(v)
    v.name, v.languages, v.gender, v.age, v.accent = vi.name, vi.languages, vi.gender, vi.age, vi.accent
    v.preview_url, v.licence, v.caps = vi.preview_url, vi.licence, {**vi.caps.model_dump(), "style": vi.style}
    if source == "library":
        v.in_account = in_account and not vi.needs_add_to_account
    if owner and not v.owner_id:
        v.owner_id = owner
    db.flush()
    return v


def sync_catalog(db: Session, language: str = "", filters: dict | None = None, provider: str | None = None) -> list[Voice]:
    vp = registry.get("voices", provider)
    infos = run_connector(vp, "list_voices", lambda: vp.list_voices(language, filters), retries=2)
    return [upsert(db, vi) for vi in infos]


def active_provider() -> str:
    """Provider name of the configured voices service: 'fake', 'elevenlabs', 'google'."""
    return registry.configured_name("voices").split("_")[0]


def usable(v: Voice) -> bool:
    """A voice only works with the service that owns it (clones count as that service's voices too)."""
    return v.provider == active_provider()


def suggest(db: Session, gender: str, lang: str, used: set[str]) -> Voice | None:
    q = [v for v in db.query(Voice).filter(Voice.in_account.is_(True)).all()
         if usable(v) and (not lang or lang in (v.languages or [lang]))]
    pri = lambda v: (v.gender != gender if gender else 0, v.id in used, v.source == "clone")  # noqa: E731
    return sorted(q, key=pri)[0] if q else None


def ensure_in_account(db: Session, v: Voice, user_id: str | None = None) -> Voice:
    """Library voices must be added to the account before API use: explicit step, logged."""
    if v.in_account:
        return v
    from app.services.common import audit

    vp = registry.get("voices", v.provider if v.provider in registry.names("voices") else None)
    new_id = run_connector(vp, "add_to_account", lambda: vp.add_to_account(v.provider_voice_id), retries=2)
    v.provider_voice_id, v.in_account = new_id, True
    db.add(VoiceLibraryItem(voice_id=v.id, added_by=user_id or "system"))
    audit(db, user_id, "voice.add_to_account", target=v.id)
    return v


def clone_sample_lines(db: Session, speaker: Speaker, max_s: float = 120.0, limit: int = 40) -> list[dict]:
    """Best clean lines: only this speaker talking (no overlap flags), longest runs first, up to the target length."""
    segs = db.query(Segment).filter_by(speaker_id=speaker.id, suspect_overlap=False, kind="dialogue").all()
    others = db.query(Segment).filter(Segment.project_id == speaker.project_id, Segment.speaker_id != speaker.id).all()

    def clean(s: Segment) -> bool:
        return not any(o.start_ms < s.end_ms and o.end_ms > s.start_ms for o in others)

    cand = [s for s in segs if clean(s) and s.dur_ms >= 1500]
    cand.sort(key=lambda s: (-s.confidence, -s.dur_ms))
    chosen, total = [], 0.0
    for s in cand:
        if total >= max_s or len(chosen) >= limit:
            break
        chosen.append({"segment_id": s.id, "start_ms": s.start_ms, "end_ms": s.end_ms, "score": round(s.confidence * min(s.dur_ms, 8000) / 8000, 3)})
        total += s.dur_ms / 1000
    return sorted(chosen, key=lambda c: c["start_ms"])


def require_voice(db: Session, vid: str | None) -> Voice:
    v = db.get(Voice, vid) if vid else None
    if not v:
        raise ApiError(400, "Choose a voice for this speaker first.", "no_voice")
    return v


_ = now
