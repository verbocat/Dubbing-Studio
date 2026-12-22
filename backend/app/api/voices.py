"""Voices section: explore, my voices, preview, clone wizard (consent-gated), delete with replacement."""
from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import soundfile as sf
from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.deps import page_out, paginate, rate_limit
from app.audio import ff
from app.auth.provider import Access, CurrentUser, current_user, get_access, project_access, role_at_least
from app.connectors import registry
from app.connectors.base import PermanentError, content_hash, run_connector
from app.core import crypto
from app.core.config import get_settings
from app.core.errors import ApiError, forbidden, not_found
from app.core.timebase import SR, ms_to_s
from app.db.base import get_db
from app.models import CloneConsent, Segment, Speaker, Voice, VoiceLibraryItem
from app.models.core import now
from app.services import tts as tsvc
from app.services import voices as vsvc
from app.services.common import audit, pkey
from app.services.languages import normalize
from app.storage.local import get_storage, sign_url

router = APIRouter(tags=["voices"])
STAFF = ("admin", "coordinator")
SAMPLE_TEXT = {
    "en": "Hello, this is how my voice sounds in your project.", "hi": "नमस्ते, आपके प्रोजेक्ट में मेरी आवाज़ ऐसी सुनाई देगी।",
    "es": "Hola, así suena mi voz en tu proyecto.", "fr": "Bonjour, voici comment ma voix sonne dans votre projet.",
    "de": "Hallo, so klingt meine Stimme in deinem Projekt.", "it": "Ciao, ecco come suona la mia voce nel tuo progetto.",
    "pt": "Olá, é assim que minha voz soa no seu projeto.", "ar": "مرحبًا، هكذا يبدو صوتي في مشروعك.",
    "ur": "ہیلو، آپ کے پروجیکٹ میں میری آواز ایسی سنائی دے گی۔", "bn": "নমস্কার, আপনার প্রজেক্টে আমার কণ্ঠ এমন শোনাবে।",
    "mr": "नमस्कार, तुमच्या प्रोजेक्टमध्ये माझा आवाज असा ऐकू येईल.", "gu": "નમસ્તે, તમારા પ્રોજેક્ટમાં મારો અવાજ આવો સંભળાશે.",
    "pa": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ, ਤੁਹਾਡੇ ਪ੍ਰੋਜੈਕਟ ਵਿੱਚ ਮੇਰੀ ਆਵਾਜ਼ ਇਸ ਤਰ੍ਹਾਂ ਸੁਣਾਈ ਦੇਵੇਗੀ।", "ta": "வணக்கம், உங்கள் திட்டத்தில் என் குரல் இப்படித்தான் ஒலிக்கும்.",
    "te": "నమస్కారం, మీ ప్రాజెక్ట్‌లో నా గొంతు ఇలా వినిపిస్తుంది.", "kn": "ನಮಸ್ಕಾರ, ನಿಮ್ಮ ಪ್ರಾಜೆಕ್ಟ್‌ನಲ್ಲಿ ನನ್ನ ಧ್ವನಿ ಹೀಗೆ ಕೇಳಿಸುತ್ತದೆ.",
    "ml": "നമസ്കാരം, നിങ്ങളുടെ പ്രോജക്റ്റിൽ എന്റെ ശബ്ദം ഇങ്ങനെയാണ് കേൾക്കുക.", "zh": "你好，这就是我的声音在你的项目中的效果。",
    "ja": "こんにちは、あなたのプロジェクトでは私の声はこのように聞こえます。", "ko": "안녕하세요, 프로젝트에서 제 목소리는 이렇게 들립니다.",
    "ru": "Здравствуйте, так звучит мой голос в вашем проекте.", "tr": "Merhaba, projenizde sesim böyle duyulacak.",
    "id": "Halo, beginilah suara saya di proyek Anda.", "vi": "Xin chào, đây là giọng của tôi trong dự án của bạn.",
    "th": "สวัสดี นี่คือเสียงของฉันในโปรเจกต์ของคุณ", "nl": "Hallo, zo klinkt mijn stem in jouw project.",
    "pl": "Cześć, tak brzmi mój głos w twoim projekcie.",
}


def _sample(lang: str) -> str:
    return SAMPLE_TEXT.get(normalize(lang), SAMPLE_TEXT["en"])


def voice_out(v: Voice, db: Session, user: CurrentUser | None = None) -> dict:
    uses = db.query(func.count(Speaker.id)).filter_by(voice_id=v.id).scalar() or 0
    lib = db.query(VoiceLibraryItem).filter_by(voice_id=v.id).first()
    return {"id": v.id, "provider": v.provider, "name": v.name, "languages": v.languages, "gender": v.gender, "age": v.age, "accent": v.accent,
            "preview_url": v.preview_url, "licence": v.licence, "caps": v.caps, "source": v.source, "in_account": v.in_account,
            "usable": vsvc.usable(v), "project_id": v.project_id, "owner_id": v.owner_id, "shared": v.shared, "favourite": v.favourite, "tags": v.tags, "notes": v.notes,
            "consent": bool(v.consent_id), "consent_id": v.consent_id, "last_used": v.last_used.isoformat() if v.last_used else None,
            "created_at": v.created_at.isoformat(), "projects_using": uses, "spend_usd": round(lib.spend_usd, 3) if lib else 0.0}


def _visible(q, user: CurrentUser):
    if user.role == "admin":
        return q
    return q.filter(or_(Voice.shared.is_(True), Voice.owner_id == user.id))


@router.get("/voices")
def list_voices(scope: str = "mine", q: str = "", language: str = "", gender: str = "", age: str = "", accent: str = "", source: str = "",
                sort: str = "name", page: int = 1, page_size: int = 40, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    off, n = paginate(page, page_size)
    qq = _visible(db.query(Voice), user)
    if scope == "mine":
        qq = qq.filter(Voice.in_account.is_(True))
    if q:
        qq = qq.filter(Voice.name.ilike(f"%{q}%"))
    if gender:
        qq = qq.filter(Voice.gender == gender)
    if age:
        qq = qq.filter(Voice.age == age)
    if accent:
        qq = qq.filter(Voice.accent.ilike(f"%{accent}%"))
    if source:
        qq = qq.filter(Voice.source == source)
    rows = qq.order_by({"recent": Voice.last_used.desc(), "created": Voice.created_at.desc()}.get(sort, Voice.name)).all()
    if language:
        rows = [v for v in rows if language in (v.languages or [])]
    total = len(rows)
    return page_out([voice_out(v, db, user) for v in rows[off:off + n]], total, page, n)


@router.post("/voices/explore", dependencies=[Depends(rate_limit("explore", 60))])
def explore(body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """Browse the provider's whole public library, one page at a time (page 0 first). Only library voices come back, filtered by
    the service itself; a voice already in the account shows as the account's entry, under its real name. Each voice appears once."""
    flt = {k: body.get(k) for k in ("q", "gender", "age", "accent", "use_case", "descriptive", "sort") if body.get(k)}
    page = max(0, int(body.get("page") or 0))
    flt["page_size"] = max(10, min(int(body.get("page_size") or 50), 100))
    rows, more = vsvc.library_page(db, body.get("language", ""), flt, page)
    return {"items": [voice_out(v, db, user) for v in rows], "page": page, "has_more": more}


@router.post("/voices/sync")
def sync_account_voices(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """Read every voice in the provider account again (free: no voice is made). Fixes names and labels shown in My voices."""
    rows = vsvc.sync_catalog(db)
    return {"count": len(rows)}


@router.post("/voices/{vid}/add")
def add_voice(vid: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    v = db.get(Voice, vid) or (_ for _ in ()).throw(not_found("voice"))
    vsvc.ensure_in_account(db, v, user.id)
    v.owner_id = v.owner_id or user.id
    if not db.query(VoiceLibraryItem).filter_by(voice_id=v.id).first():
        db.add(VoiceLibraryItem(voice_id=v.id, added_by=user.id))
    return voice_out(v, db, user)


@router.patch("/voices/{vid}")
def patch_voice(vid: str, body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    v = db.get(Voice, vid) or (_ for _ in ()).throw(not_found("voice"))
    if v.owner_id != user.id and user.role not in STAFF:
        raise forbidden()
    for k in ("name", "notes", "tags", "favourite", "shared"):
        if k in body:
            setattr(v, k, body[k])
    return voice_out(v, db, user)


@router.post("/voices/{vid}/variant")
def variant(vid: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    role_at_least(user, *STAFF)
    v = db.get(Voice, vid) or (_ for _ in ()).throw(not_found("voice"))
    n = Voice(provider=v.provider, provider_voice_id=v.provider_voice_id, name=f"{v.name} (variant)", languages=v.languages, gender=v.gender, age=v.age,
              accent=v.accent, preview_url=v.preview_url, licence=v.licence, caps=v.caps, source=v.source, in_account=v.in_account, owner_id=user.id,
              consent_id=v.consent_id, project_id=v.project_id)
    db.add(n)
    db.flush()
    return voice_out(n, db, user)


@router.post("/voices/{vid}/preview", dependencies=[Depends(rate_limit("voice_preview", 40))])
def preview(vid: str, body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """Preview with the user's own sample text, or a speaker's own translated line (`segment_id`)."""
    v = db.get(Voice, vid) or (_ for _ in ()).throw(not_found("voice"))
    lang, settings, text, delivery, pron = body.get("language", "hi"), {}, body.get("text", ""), None, []
    pid = None
    if body.get("segment_id"):
        s = db.get(Segment, body["segment_id"]) or (_ for _ in ()).throw(not_found("line"))
        a = project_access(db, user, s.project_id)
        lang, settings, pron, pid = a.project.dub_lang, a.project.settings or {}, a.project.pronunciations or [], a.project.id
        text = text or strip(s.translation)
        delivery = tsvc.delivery_for(s)
    text = (text or _sample(lang))[:400]
    if not v.in_account:  # a library voice: play the service's own free sample, never add it to the account just to listen
        if v.preview_url:
            return {"url": v.preview_url, "duration": 0, "text": "", "sample": True}
        raise ApiError(422, "This library voice has no sample. Choose it to add it to your account, then preview.", "no_sample")
    vsvc.ensure_in_account(db, v, user.id)
    proj = SimpleNamespace(id=pid, dub_lang=lang, settings=settings, pronunciations=pron)
    res = tsvc.synth(proj, text, v, delivery, 1.0)  # type: ignore[arg-type]
    key = f"preview/{hashlib.sha1((v.id + text + str(delivery)).encode()).hexdigest()[:20]}.wav"
    get_storage().ensure_parent(key)
    Path(res.wav_path).replace(get_storage().path(key))
    Path(res.wav_path + ".txt").unlink(missing_ok=True)
    v.last_used = now()
    return {"url": sign_url(key, user.id), "duration": ms_to_s(res.duration_ms), "text": text}


def strip(t: str) -> str:
    from app.core.text import strip_tags

    return strip_tags(t)


def destroy_clone(db: Session, v: Voice, user_id: str | None) -> None:
    if v.source != "clone":
        return
    try:
        vp = registry.get("voices", v.provider if v.provider in registry.names("voices") else None)
        run_connector(vp, "delete_clone", lambda: vp.delete_clone(v.provider_voice_id), retries=2)
    except Exception:  # noqa: BLE001  provider may be unreachable: still remove sample and our row, and log it
        audit(db, user_id, "clone.delete_provider_failed", v.project_id, v.id)
    get_storage().delete_prefix(f"voices/{v.id}")
    audit(db, user_id, "clone.delete", v.project_id, v.id, name=f"Voice: {v.name}")
    db.delete(v)


@router.delete("/voices/{vid}")
def delete_voice(vid: str, replacement: str = "", user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    role_at_least(user, *STAFF)
    v = db.get(Voice, vid) or (_ for _ in ()).throw(not_found("voice"))
    in_use = db.query(Speaker).filter_by(voice_id=v.id).count() + db.query(Segment).filter_by(voice_override_id=v.id).count()
    if in_use:
        r = db.get(Voice, replacement) if replacement else None
        if not r or r.id == v.id:
            raise ApiError(409, f"This voice is used by {in_use} speakers or lines. Choose a replacement voice first.", "replacement_required")
        db.query(Speaker).filter_by(voice_id=v.id).update({"voice_id": r.id})
        db.query(Segment).filter_by(voice_override_id=v.id).update({"voice_override_id": r.id, "audio_stale": True})
        db.query(Segment).filter(Segment.speaker_id.in_(db.query(Speaker.id).filter_by(voice_id=r.id))).update({"audio_stale": True}, synchronize_session=False)
    if v.source == "clone":
        destroy_clone(db, v, user.id)
    else:
        v.in_account = False
        audit(db, user.id, "voice.remove", target=v.id, name=f"Voice: {v.name}")
    return {"ok": True}


# ---------------------------------------------------------------- consent and cloning
@router.post("/consents", dependencies=[Depends(rate_limit("consent", 20))])
async def create_consent(consenter: str = Form(...), scope: str = Form(...), project_id: str = Form(""), speaker_id: str = Form(""),
                         document: UploadFile = File(...), user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    role_at_least(user, *STAFF)
    if len(consenter.strip()) < 2 or len(scope.strip()) < 3:
        raise ApiError(422, "Enter who consented and what they agreed to.", "consent_incomplete")
    raw = await document.read(10 * 1024 * 1024 + 1)
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise ApiError(422, "Attach the signed consent document (up to 10 MB).", "document_required")
    c = CloneConsent(consenter=consenter.strip()[:160], scope=scope.strip()[:250], project_id=project_id or None, speaker_id=speaker_id or None, recorded_by=user.id)
    db.add(c)
    db.flush()
    key = f"consent/{c.id}/document.enc"
    get_storage().write_bytes(key, crypto.encrypt(raw))
    c.document_key = key
    audit(db, user.id, "consent.create", project_id or None, c.id, consenter=c.consenter, scope=c.scope)
    return {"id": c.id, "consenter": c.consenter, "scope": c.scope, "created_at": c.created_at.isoformat()}


@router.get("/projects/{project_id}/speakers/{sid}/clone-sample")
def clone_sample(sid: str, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    sp = db.get(Speaker, sid)
    if not sp or sp.project_id != a.project.id:
        raise not_found("speaker")
    lines = vsvc.clone_sample_lines(db, sp, max_s=float(get_settings().__dict__.get("clone_sample_s", 120)))
    segs = {s.id: s for s in db.query(Segment).filter(Segment.id.in_([x["segment_id"] for x in lines] or ["-"]))}
    for x in lines:
        x["text"] = segs[x["segment_id"]].text
    total = sum(x["end_ms"] - x["start_ms"] for x in lines) / 1000
    return {"lines": lines, "seconds": round(total, 1), "warning": "You must hold the rights to clone this actor's voice. A recorded consent is required.",
            "cross_language": a.project.source_lang != a.project.dub_lang}


def _build_sample(project_id: str, lines: list[tuple[int, int]], max_s: float) -> np.ndarray:
    voc = get_storage().path(pkey(project_id, "work", "sep", "vocals.wav"))
    parts, total = [], 0.0
    with sf.SoundFile(str(voc)) as f:
        for s, e in lines:
            f.seek(int(s * f.samplerate / 1000))
            x = f.read(int((e - s) * f.samplerate / 1000), dtype="float32", always_2d=True).mean(axis=1)
            parts.append(x)
            parts.append(np.zeros(int(0.15 * f.samplerate), dtype=np.float32))
            total += (e - s) / 1000
            if total >= max_s:
                break
    return np.concatenate(parts)[:, None] if parts else np.zeros((SR, 1), dtype=np.float32)


@router.post("/projects/{project_id}/speakers/{sid}/clone", dependencies=[Depends(rate_limit("clone", 10))])
def clone_speaker(sid: str, body: dict, a: Access = Depends(get_access), db: Session = Depends(get_db)):
    a.require_manage()
    sp = db.get(Speaker, sid)
    if not sp or sp.project_id != a.project.id:
        raise not_found("speaker")
    consent = db.get(CloneConsent, body.get("consent_id")) if body.get("consent_id") else None
    if not consent or consent.revoked:
        raise ApiError(403, "Record the actor's consent (name, scope and signed document) before cloning a voice.", "consent_required")
    if registry.uses_external_services() and not get_settings().workspace_consent:
        raise ApiError(403, "Your workspace has not agreed to send voice data to outside services.", "no_consent")
    if db.query(Voice).filter_by(project_id=a.project.id, source="clone").count() >= get_settings().max_clones_per_project:
        raise ApiError(409, "This project has reached its voice clone limit.", "clone_limit")
    ids = body.get("segment_ids")
    lines = vsvc.clone_sample_lines(db, sp)
    if ids:
        segs = {s.id: s for s in db.query(Segment).filter(Segment.id.in_(ids), Segment.project_id == a.project.id)}
        lines = [{"segment_id": i, "start_ms": segs[i].start_ms, "end_ms": segs[i].end_ms} for i in ids if i in segs]
    if not lines:
        raise ApiError(422, "No clean single-speaker lines were found to build a sample from. Pick lines by hand or upload a sample.", "no_sample")
    x = _build_sample(a.project.id, [(l["start_ms"], l["end_ms"]) for l in lines], 120.0)
    name = str(body.get("name") or f"{sp.name} (clone)")[:120]
    v = Voice(provider=registry.configured_name("voices"), provider_voice_id="pending", name=name, languages=[a.project.dub_lang, a.project.source_lang],
              gender=sp.gender, age=sp.age, source="clone", project_id=a.project.id, owner_id=a.user.id, consent_id=consent.id, shared=False,
              in_account=True, caps={"supports_tags": True, "supports_rate": True})
    db.add(v)
    db.flush()
    with tempfile.TemporaryDirectory(dir=get_settings().tmp_dir) as td:
        wav = Path(td, "sample.wav")
        ff.write_wav(wav, x)
        get_storage().write_bytes(f"voices/{v.id}/sample.enc", crypto.encrypt(wav.read_bytes()))  # encrypted at rest
        vp = registry.get("voices")
        try:
            v.provider_voice_id = run_connector(vp, "create_clone", lambda: vp.create_clone(name, [str(wav)], a.project.dub_lang, consent.id),
                                                units=len(x) / SR, project_id=a.project.id, retries=2)
        except (PermanentError, ApiError, Exception) as e:  # noqa: BLE001  fall back to a suggested library voice with a banner
            get_storage().delete_prefix(f"voices/{v.id}")
            db.delete(v)
            alt = vsvc.suggest(db, sp.gender, a.project.dub_lang, set())
            if alt:
                sp.voice_id = alt.id
            audit(db, a.user.id, "clone.failed", a.project.id, sp.id, error=str(e)[:100])
            return {"voice": voice_out(alt, db) if alt else None, "fallback": True,
                    "banner": "Cloning did not work, so a suggested library voice was assigned instead. You can try again with different lines."}
    sp.voice_id = v.id
    sp.voice_locked = False
    db.query(Segment).filter(Segment.speaker_id == sp.id, Segment.voice_override_id.is_(None)).update({"audio_stale": True})
    audit(db, a.user.id, "clone.create", a.project.id, v.id, speaker=sp.id, consent=consent.id, seconds=round(len(x) / SR, 1))
    sample_line = next((s for s in db.query(Segment).filter_by(speaker_id=sp.id).order_by(Segment.start_ms) if s.translation), None)
    text = strip(sample_line.translation) if sample_line else _sample(a.project.dub_lang)
    out = {"voice": voice_out(v, db), "fallback": False, "lines_used": len(lines)}
    try:
        res = tsvc.synth(a.project, text[:300], v, None, 1.0)
        key = f"preview/clone_{v.id}.wav"
        get_storage().ensure_parent(key)
        Path(res.wav_path).replace(get_storage().path(key))
        Path(res.wav_path + ".txt").unlink(missing_ok=True)
        out["preview_url"] = sign_url(key, a.user.id)
    except Exception:  # noqa: BLE001
        out["preview_url"] = None
    if a.project.source_lang != a.project.dub_lang:
        out["warning"] = "Cloning across languages can drift in accent. Compare the preview with a library voice before approving."
    return out


@router.post("/voices/clone-upload", dependencies=[Depends(rate_limit("clone", 10))])
async def clone_from_upload(name: str = Form(...), consent_id: str = Form(...), language: str = Form("hi"), files: list[UploadFile] = File(...),
                            user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """'Create a voice' wizard: clone from an uploaded sample or recording."""
    role_at_least(user, *STAFF)
    consent = db.get(CloneConsent, consent_id)
    if not consent or consent.revoked:
        raise ApiError(403, "Record the speaker's consent before cloning a voice.", "consent_required")
    if registry.uses_external_services() and not get_settings().workspace_consent:
        raise ApiError(403, "Your workspace has not agreed to send voice data to outside services.", "no_consent")
    v = Voice(provider=registry.configured_name("voices"), provider_voice_id="pending", name=name[:120], languages=[language], source="clone",
              owner_id=user.id, consent_id=consent.id, shared=False, caps={"supports_tags": True, "supports_rate": True})
    db.add(v)
    db.flush()
    with tempfile.TemporaryDirectory(dir=get_settings().tmp_dir) as td:
        paths = []
        for i, f in enumerate(files[:5]):
            raw = Path(td, f"in{i}.bin")
            raw.write_bytes(await f.read(40 * 1024 * 1024))
            try:
                ff.probe(raw)
            except ff.FFError as e:
                raise ApiError(422, str(e), "invalid_audio") from e
            out = Path(td, f"s{i}.wav")
            ff.ffmpeg(["-i", str(raw), "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(out)])
            paths.append(str(out))
        for i, p in enumerate(paths):
            get_storage().write_bytes(f"voices/{v.id}/sample{i}.enc", crypto.encrypt(Path(p).read_bytes()))
        vp = registry.get("voices")
        try:
            v.provider_voice_id = run_connector(vp, "create_clone", lambda: vp.create_clone(name, paths, language, consent.id), retries=2)
        except Exception as e:  # noqa: BLE001
            get_storage().delete_prefix(f"voices/{v.id}")
            db.delete(v)
            db.commit()
            raise ApiError(502, f"Cloning failed: {str(e)[:120]}", "clone_failed") from e
    audit(db, user.id, "clone.create", None, v.id, consent=consent.id, source="upload")
    return voice_out(v, db, user)


_ = (uuid, content_hash)
