"""Voice catalog cache, suggestion, assignment, clone sample selection."""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.connectors import registry
from app.connectors.base import VoiceInfo, run_connector
from app.core.errors import ApiError
from app.db.base import share_session
from app.models import Segment, Speaker, Voice, VoiceLibraryItem
from app.models.core import now


def _placeholder(name: str) -> bool:
    from app.connectors.real.elevenlabs import is_placeholder_name

    return is_placeholder_name(name)


def _better_name(current: str, incoming: str) -> str:
    """Keep a real name: an incoming placeholder (nd_xxxx, given by an older build when adding a library voice) never replaces one."""
    if not incoming:
        return current
    if current and _placeholder(incoming) and not _placeholder(current):
        return current
    return incoming


def _fill(v: Voice, vi: VoiceInfo) -> None:
    """Refresh a cached voice from the service. Keys we added ourselves (cps_by_lang: measured speaking speeds) survive."""
    v.name = _better_name(v.name, vi.name)
    v.languages = vi.languages or v.languages
    v.gender, v.age, v.accent = vi.gender or v.gender, vi.age or v.age, vi.accent or v.accent
    v.preview_url = vi.preview_url or v.preview_url
    caps = {**(v.caps or {}), **vi.caps.model_dump(), "style": vi.style or (v.caps or {}).get("style", "")}
    if vi.primary_language:
        caps["primary_language"] = vi.primary_language
    if vi.use_case:
        caps["use_case"] = vi.use_case
    if vi.descriptive:
        caps["descriptive"] = vi.descriptive
    v.caps = caps


def upsert(db: Session, vi: VoiceInfo, *, in_account: bool = True, source: str = "library", owner: str | None = None) -> Voice:
    v = db.query(Voice).filter_by(provider=vi.provider, provider_voice_id=vi.provider_voice_id).one_or_none()
    if not v and "/" in vi.provider_voice_id:  # a library voice that was already added now lives in the account under its own id
        acct = vi.account_voice_id or vi.provider_voice_id.split("/", 1)[1]
        added = db.query(Voice).filter_by(provider=vi.provider, provider_voice_id=acct, in_account=True).one_or_none()
        if added:
            # the library knows the voice's real name, language and labels: the account copy may only have a placeholder name
            if _placeholder(added.name) or not added.name:
                added.name = vi.name or added.name
            if not (added.caps or {}).get("primary_language") and vi.primary_language:
                added.caps = {**(added.caps or {}), "primary_language": vi.primary_language}
            added.languages = added.languages or vi.languages
            added.gender, added.age = added.gender or vi.gender, added.age or vi.age
            added.preview_url = added.preview_url or vi.preview_url
            db.flush()
            return added
        if vi.account_voice_id:  # in the account already, but not in our list yet
            vi = vi.model_copy(update={"provider_voice_id": vi.account_voice_id, "needs_add_to_account": False})
            v = db.query(Voice).filter_by(provider=vi.provider, provider_voice_id=vi.provider_voice_id).one_or_none()
    if not v:
        v = Voice(provider=vi.provider, provider_voice_id=vi.provider_voice_id, name=vi.name, source=source)
        db.add(v)
    _fill(v, vi)
    v.licence = vi.licence or v.licence
    if source == "library":
        v.in_account = in_account and not vi.needs_add_to_account
    if owner and not v.owner_id:
        v.owner_id = owner
    db.flush()
    return v


def sync_catalog(db: Session, language: str = "", filters: dict | None = None, provider: str | None = None) -> list[Voice]:
    vp = registry.get("voices", provider)
    with share_session(db):
        infos = fetch_catalog(vp, language, filters)
    return store_catalog(db, infos)


def fetch_catalog(vp, language: str = "", filters: dict | None = None) -> list[VoiceInfo]:
    """The account's voices as the service lists them (an outside call only: safe in a worker thread)."""
    return run_connector(vp, "list_voices", lambda: vp.list_voices(language, filters), retries=2)


def store_catalog(db: Session, infos: list[VoiceInfo]) -> list[Voice]:
    return _unique([upsert(db, vi) for vi in infos])


def _unique(rows: list[Voice]) -> list[Voice]:
    seen: set[str] = set()
    out = []
    for v in rows:
        if v.id not in seen:
            seen.add(v.id)
            out.append(v)
    return out


def library_page(db: Session, language: str = "", filters: dict | None = None, page: int = 0) -> tuple[list[Voice], bool]:
    """One page of the provider's public library, cached as voices. A voice that is already in the account comes back as the
    account's own entry (with its real name), and each voice appears once."""
    vp = registry.get("voices")
    with share_session(db):
        infos, more = fetch_library_page(vp, language, filters, page)
    return store_library_page(db, infos), more


def fetch_library_page(vp, language: str = "", filters: dict | None = None, page: int = 0) -> tuple[list[VoiceInfo], bool]:
    """One page of the library as the service gives it (an outside call only: safe in a worker thread)."""
    infos, more = run_connector(vp, "search_library", lambda: vp.search_library(language, filters or {}, page), retries=2)
    return infos, bool(more)


def store_library_page(db: Session, infos: list[VoiceInfo]) -> list[Voice]:
    return _unique([upsert(db, vi, in_account=not vi.needs_add_to_account) for vi in infos])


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
    vp = provider_of(v)
    with share_session(db):
        new_id = add_remote(vp, v.provider_voice_id, v.name)
    return mark_added(db, v, new_id, user_id)


def provider_of(v: Voice):
    return registry.get("voices", v.provider if v.provider in registry.names("voices") else None)


def add_remote(vp, provider_voice_id: str, name: str) -> str:
    """Add a library voice to the account at the service; returns its id there (an outside call only: safe in a worker thread)."""
    return run_connector(vp, "add_to_account", lambda: vp.add_to_account(provider_voice_id, name), retries=2)


def _preview_pitch(vp, url: str, key: str) -> float | None:
    """Median speaking pitch (Hz) of a voice's preview clip; 0.0 when the clip has no clear voice; None when there is no clip.
    An outside call and local maths only: safe in a worker thread."""
    import uuid

    from app.audio import ff
    from app.audio.pitch import median_pitch
    from app.core.config import get_settings

    tmp = get_settings().tmp_dir / f"preview_{key}_{uuid.uuid4().hex[:8]}"
    wav = tmp.with_suffix(".wav")
    try:
        if not vp.preview_audio(url, str(tmp)):
            return None
        ff.ffmpeg(["-i", str(tmp), "-ac", "1", "-ar", "16000", str(wav)], timeout=60)  # previews are mp3 or wav
        return median_pitch(str(wav)) or 0.0
    finally:
        tmp.unlink(missing_ok=True)
        wav.unlink(missing_ok=True)


def measure_pitch(db: Session, voices: list[Voice]) -> int:
    """Measure the real pitch of voices from their free preview clips, all at the same time, and keep it in caps.pitch_hz
    (measured once per voice). A library voice's gender and age labels are written by whoever made it and can be wrong: a voice
    labelled "male" can sound like a woman or a child. Never raises; returns how many voices were measured now."""
    import logging

    from app.connectors.base import run_parallel

    todo = list({v.id: v for v in voices if v.preview_url and "pitch_hz" not in (v.caps or {})}.values())
    if not todo:
        return 0
    try:
        jobs = [(provider_of(v), v.preview_url, v.id) for v in todo]  # plain values: the workers never touch the session
        got = run_parallel(lambda j: _preview_pitch(*j), jobs, max_workers=8)
    except Exception as exc:  # noqa: BLE001  the labels still decide when nothing can be measured
        logging.getLogger("voices").warning("voice pitch not measured: %s", exc)
        return 0
    n = 0
    for v, (hz, err) in zip(todo, got):
        if err is not None:
            logging.getLogger("voices").warning("pitch of voice %s not measured: %s", v.name, err)
            continue
        if hz is None:  # the service has no preview clip for it
            continue
        v.caps = {**(v.caps or {}), "pitch_hz": round(float(hz), 1)}
        n += 1
    if n:
        db.flush()
    return n


def mark_added(db: Session, v: Voice, new_id: str, user_id: str | None = None) -> Voice:
    from app.services.common import audit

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
