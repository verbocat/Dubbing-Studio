"""Admin: connector health, cost and usage, budget caps / kill switch, audit log, TTS + Separation labs."""
from __future__ import annotations

import time
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.deps import page_out, paginate, rate_limit
from app.audio import ff
from app.auth.provider import CurrentUser, current_user, require_roles, role_at_least
from app.connectors import registry
from app.connectors.base import run_connector, spend
from app.core import runtime
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.timebase import ms_to_s
from app.db.base import get_db
from app.models import AuditLog, ConnectorCall, LabResult, Voice
from app.models.core import now
from app.services import tts as tsvc
from app.services.common import audit, pkey
from app.storage.local import get_storage, sign_url

router = APIRouter(tags=["admin"])
Staff = Depends(require_roles("admin", "coordinator"))


@router.get("/admin/connectors")
def connectors(user: CurrentUser = Depends(require_roles("admin", "coordinator"))):
    kinds = []
    for kind in registry._CLASSES:
        kinds.append({"kind": kind, "active": registry.configured_name(kind), "available": registry.names(kind)})
    return {"health": registry.health_all(), "kinds": kinds, "runtime": runtime.current(), "spend_today": round(spend(since_hours=24), 4)}


@router.patch("/admin/runtime")
def set_runtime(body: dict, user: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    out = runtime.update(body)
    audit(db, user.id, "runtime.update", data=body) if False else audit(db, user.id, "runtime.update", changes=body)
    return out


@router.get("/admin/usage")
def usage(days: int = 14, user: CurrentUser = Depends(require_roles("admin", "coordinator")), db: Session = Depends(get_db)):
    since = now() - timedelta(days=max(1, min(90, days)))
    by_conn = db.query(ConnectorCall.connector, func.count(ConnectorCall.id), func.sum(ConnectorCall.cost_usd), func.avg(ConnectorCall.latency_ms)) \
        .filter(ConnectorCall.created_at >= since).group_by(ConnectorCall.connector).all()
    by_status = dict(db.query(ConnectorCall.status, func.count(ConnectorCall.id)).filter(ConnectorCall.created_at >= since).group_by(ConnectorCall.status).all())
    by_day = db.query(func.date(ConnectorCall.created_at), func.sum(ConnectorCall.cost_usd)).filter(ConnectorCall.created_at >= since) \
        .group_by(func.date(ConnectorCall.created_at)).all()
    by_proj = db.query(ConnectorCall.project_id, func.sum(ConnectorCall.cost_usd)).filter(ConnectorCall.created_at >= since, ConnectorCall.project_id.isnot(None)) \
        .group_by(ConnectorCall.project_id).order_by(func.sum(ConnectorCall.cost_usd).desc()).limit(20).all()
    return {"by_connector": [{"connector": c, "calls": n, "cost_usd": round(float(s or 0), 4), "avg_latency_ms": int(l or 0)} for c, n, s, l in by_conn],
            "by_status": by_status, "by_day": [{"day": str(d), "cost_usd": round(float(s or 0), 4)} for d, s in by_day],
            "by_project": [{"project_id": p, "cost_usd": round(float(s or 0), 4)} for p, s in by_proj],
            "budget": {"daily": get_settings().daily_budget_usd, "project": get_settings().project_budget_usd, "spent_today": round(spend(since_hours=24), 4)}}


@router.get("/admin/audit")
def audit_log(page: int = 1, page_size: int = 50, action: str = "", user: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    off, n = paginate(page, page_size)
    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action.like(f"{action}%"))
    q = q.order_by(AuditLog.id.desc())
    return page_out([{"id": r.id, "user_id": r.user_id, "action": r.action, "project_id": r.project_id, "target": r.target, "data": r.data,
                      "created_at": r.created_at.isoformat()} for r in q.offset(off).limit(n)], q.count(), page, n)


# ---------------------------------------------------------------- labs
@router.post("/labs/tts", dependencies=[Depends(rate_limit("lab_tts", 20))])
def lab_tts(body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """Same lines through several providers/voices (and delivery variants) side by side. Blind mode is a UI concern: labels are returned shuffled-ready."""
    role_at_least(user, "admin", "coordinator")
    text = str(body.get("text", ""))[:400].strip()
    if not text:
        raise ApiError(422, "Enter a line to test.", "empty")
    lang = body.get("language", "hi")
    variants = body.get("variants") or [{}]
    out = []
    for combo in body.get("targets", [])[:8]:
        v = db.get(Voice, combo.get("voice_id"))
        if not v:
            continue
        for var in variants[:4]:
            from app.connectors.base import Delivery

            d = Delivery(**{k: var[k] for k in ("emotion", "intensity", "pace", "volume", "tags", "notes") if k in var}) if var else None
            proj = SimpleNamespace(id=None, dub_lang=lang, settings={"tts_model": combo.get("model", "")}, pronunciations=[])
            t0 = time.time()
            try:
                res = tsvc.synth(proj, text, v, d, 1.0, provider=combo.get("provider"))  # type: ignore[arg-type]
            except Exception as e:  # noqa: BLE001
                out.append({"label": combo.get("provider", "?"), "voice": v.name, "error": str(e)[:120]})
                continue
            key = f"preview/lab_{uuid.uuid4().hex[:12]}.wav"
            get_storage().ensure_parent(key)
            Path(res.wav_path).replace(get_storage().path(key))
            Path(res.wav_path + ".txt").unlink(missing_ok=True)
            out.append({"provider": combo.get("provider") or registry.configured_name("tts"), "voice": v.name, "variant": var, "url": sign_url(key, user.id),
                        "duration": ms_to_s(res.duration_ms), "latency_ms": int((time.time() - t0) * 1000),
                        "est_cost_usd": round(len(text) * 0.0003, 4), "sent_text": res.sent_text})
    return {"results": out}


@router.post("/labs/separation", dependencies=[Depends(rate_limit("lab_sep", 6))])
def lab_separation(body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    role_at_least(user, "admin", "coordinator")
    from app.auth.provider import project_access

    a = project_access(db, user, body.get("project_id", ""))
    st = get_storage()
    src = pkey(a.project.id, "work", "audio48.wav")
    if not st.exists(src):
        raise ApiError(409, "Run the project's extract step first.", "not_ready")
    start, dur = max(0.0, float(body.get("start", 0))), min(60.0, float(body.get("duration", 20)))
    clip = st.ensure_parent(pkey(a.project.id, "work", f"lab_clip_{uuid.uuid4().hex[:6]}.wav"))
    ff.ffmpeg(["-i", str(st.path(src)), "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", str(clip)])
    results = []
    for name in body.get("connectors", ["fake"])[:4]:
        conn = registry.get("separation", name)
        out = st.ensure_parent(pkey(a.project.id, "work", f"lab_{uuid.uuid4().hex[:6]}", "x.wav")).parent
        t0 = time.time()
        try:
            r = run_connector(conn, "separate", lambda: conn.separate(str(clip), str(out)), units=dur, project_id=a.project.id, retries=1)
        except Exception as e:  # noqa: BLE001
            results.append({"connector": name, "error": str(e)[:150]})
            continue
        rel = lambda p: str(Path(p).resolve().relative_to(st.root)).replace("\\", "/")  # noqa: E731
        results.append({"connector": name, "device": r.device, "seconds": round(time.time() - t0, 2), "vocals_url": sign_url(rel(r.vocals), user.id),
                        "background_url": sign_url(rel(r.background), user.id)})
    clip.unlink(missing_ok=True)
    row = LabResult(kind="separation", user_id=user.id, data={"project": a.project.id, "results": [{k: v for k, v in r.items() if "url" not in k} for r in results]})
    db.add(row)
    return {"results": results, "id": row.id}


@router.post("/labs/rate")
def lab_rate(body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    kind = body.get("kind", "tts")
    if kind not in ("tts", "separation"):
        raise ApiError(422, "Kind must be tts or separation.", "bad_kind")
    db.add(LabResult(kind=kind, user_id=user.id, data={"ratings": body.get("ratings", {}), "note": str(body.get("note", ""))[:300]}))
    return {"ok": True}


@router.get("/labs/results")
def lab_results(kind: str = "", user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    q = db.query(LabResult).filter_by(user_id=user.id)
    if kind:
        q = q.filter_by(kind=kind)
    return {"items": [{"id": r.id, "kind": r.kind, "data": r.data, "created_at": r.created_at.isoformat()} for r in q.order_by(LabResult.created_at.desc()).limit(50)]}


_ = ApiError
