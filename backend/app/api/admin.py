"""Admin: connector health, cost and usage, budget caps / kill switch, audit log, TTS + Separation labs."""
from __future__ import annotations

import time
import uuid
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.deps import page_out, paginate, rate_limit
from app.audio import ff
from app.auth.provider import CurrentUser, current_user, require_roles, role_at_least
from app.connectors import registry
from app.core import brand
from app.connectors.base import run_connector, spend
from app.core import runtime
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.timebase import ms_to_s
from app.db.base import get_db
from app.models import AuditLog, CloneConsent, ConnectorCall, Job, LabResult, Project, QcIssue, Segment, Speaker, User, Voice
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
        names = registry.names(kind)
        kinds.append({"kind": kind, "active": registry.configured_name(kind), "available": names, "labels": {n: brand.label(n) for n in names}})
    # ids stay as they are (the labs send them back); "label" and scrubbed "detail" are what the screen shows
    health = [{**h, "label": brand.label(h.get("name")), "detail": brand.scrub(str(h.get("detail") or ""))} for h in registry.health_all()]
    return {"health": health, "kinds": kinds, "runtime": runtime.current(), "spend_today": round(spend(since_hours=24), 4)}


@router.patch("/admin/runtime")
def set_runtime(body: dict, user: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    out = runtime.update(body)
    audit(db, user.id, "runtime.update", data=body) if False else audit(db, user.id, "runtime.update", changes=body)
    return out


@router.get("/admin/usage")
def usage(days: int = 14, tz_offset_min: int = 0, user: CurrentUser = Depends(require_roles("admin", "coordinator")), db: Session = Depends(get_db)):
    """Spend and call counts for the last `days` calendar days in the viewer's time zone.

    tz_offset_min is minutes east of UTC (India = 330). Every figure is summed from the same rows, and cost only
    counts successful calls, the same rule the budget guard (spend()) uses, so the totals always agree.
    """
    days = max(1, min(90, days))
    off = timedelta(minutes=max(-840, min(840, int(tz_offset_min))))
    today = (now() + off).date()
    first = today - timedelta(days=days - 1)
    since = datetime.combine(first, dtime.min) - off  # local midnight of the first day, in UTC like the stored times
    rows = db.query(ConnectorCall.connector, ConnectorCall.status, ConnectorCall.cost_usd, ConnectorCall.latency_ms, ConnectorCall.project_id,
                    ConnectorCall.created_at).filter(ConnectorCall.created_at >= since).all()
    per_day = {first + timedelta(days=i): [0.0, 0] for i in range(days)}
    per_conn: dict[str, list] = {}
    per_status: dict[str, int] = {}
    per_proj: dict[str, float] = {}
    for conn, status, cost, lat, pid, at in rows:
        paid = float(cost or 0) if status == "ok" else 0.0
        day = per_day.get((at + off).date())
        if day is not None:
            day[0] += paid
            day[1] += 1
        c = per_conn.setdefault(conn, [0, 0.0, 0])
        c[0] += 1
        c[1] += paid
        c[2] += int(lat or 0)
        per_status[status] = per_status.get(status, 0) + 1
        if pid:
            per_proj[pid] = per_proj.get(pid, 0.0) + paid
    top = sorted(per_proj.items(), key=lambda kv: -kv[1])[:20]
    names = dict(db.query(Project.id, Project.name).filter(Project.id.in_([p for p, _ in top])).all()) if top else {}
    return {"by_connector": sorted([{"connector": k, "label": brand.label(k), "calls": n, "cost_usd": round(cst, 4), "avg_latency_ms": int(lat / n) if n else 0}
                                    for k, (n, cst, lat) in per_conn.items()], key=lambda r: -r["cost_usd"]),
            "by_status": per_status,
            "by_day": [{"day": d.isoformat(), "cost_usd": round(v[0], 4), "calls": v[1]} for d, v in per_day.items()],
            "by_project": [{"project_id": p, "name": names.get(p, ""), "cost_usd": round(c, 4)} for p, c in top],
            "total_usd": round(sum(v[0] for v in per_day.values()), 4), "today_usd": round(per_day[today][0], 4),
            "budget": {"daily": get_settings().daily_budget_usd, "project": get_settings().project_budget_usd, "spent_today": round(spend(since_hours=24), 4)}}


def _audit_names(db: Session, rows: list[AuditLog]) -> tuple[dict, dict, dict]:
    """Readable names for the people, projects and changed things in a page of audit rows (one query per table)."""
    uids = {r.user_id for r in rows if r.user_id}
    pids = {r.project_id for r in rows if r.project_id}
    ids = {r.target for r in rows if r.target} | {str((r.data or {}).get(k)) for r in rows for k in ("voice", "speaker") if (r.data or {}).get(k)}
    people = {u.id: u for u in db.query(User).filter(User.id.in_(uids | ids)).all()} if uids | ids else {}
    projects = dict(db.query(Project.id, Project.name).filter(Project.id.in_(pids | ids)).all()) if pids | ids else {}
    gone = pids - set(projects)
    if gone:  # a deleted project's name was saved on its delete entry: use it for that project's older entries too
        for r in db.query(AuditLog).filter(AuditLog.action == "project.delete", AuditLog.project_id.in_(gone)):
            if (r.data or {}).get("project_name"):
                projects[r.project_id] = f"{r.data['project_name']} (deleted)"
    things: dict[str, str] = {}
    if ids:
        for v in db.query(Voice.id, Voice.name).filter(Voice.id.in_(ids)):
            things[v.id] = f"Voice: {v.name}"
        for sp in db.query(Speaker.id, Speaker.name, Speaker.label).filter(Speaker.id.in_(ids)):
            things[sp.id] = f"Speaker: {sp.name or sp.label}"
        for sg in db.query(Segment.id, Segment.idx, Segment.text).filter(Segment.id.in_(ids)):
            things[sg.id] = f"Line {sg.idx + 1}: {(sg.text or '')[:40]}"
        for j in db.query(Job.id, Job.kind).filter(Job.id.in_(ids)):
            things[j.id] = f"Job: {j.kind}"
        for c in db.query(CloneConsent.id, CloneConsent.consenter).filter(CloneConsent.id.in_(ids)):
            things[c.id] = f"Consent: {c.consenter}"
        for q in db.query(QcIssue.id, QcIssue.check).filter(QcIssue.id.in_(ids)):
            things[q.id] = f"QC issue: {q.check}"
        for uid, u in people.items():
            things.setdefault(uid, f"User: {u.name or u.email}")
        for pid, name in projects.items():
            things.setdefault(pid, f"Project: {name}")
    return people, projects, things


def _audit_target_name(r: AuditLog, things: dict) -> str:
    if r.target and r.target in things:
        return things[r.target]
    d = r.data or {}
    if d.get("name"):  # saved at the time for things that are deleted (project, clone)
        return str(d["name"])
    if r.action == "segment.delete" and d.get("text"):
        return f"Deleted line: {d['text']}"
    if r.target:
        return "(deleted)"
    return ""


@router.get("/admin/audit")
def audit_log(page: int = 1, page_size: int = 50, action: str = "", user: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    off, n = paginate(page, page_size)
    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action.like(f"{action}%"))
    q = q.order_by(AuditLog.id.desc())
    rows = q.offset(off).limit(n).all()
    people, projects, things = _audit_names(db, rows)
    out = []
    for r in rows:
        who = people.get(r.user_id) if r.user_id else None
        d = dict(r.data or {})
        if d.get("voice") in things:
            d["voice_name"] = things[d["voice"]].removeprefix("Voice: ")
        out.append({"id": r.id, "user_id": r.user_id, "action": r.action, "project_id": r.project_id, "target": r.target, "data": d,
                    "who": (who.name or who.email) if who else ("System" if not r.user_id else "(removed user)"),
                    "who_email": who.email if who else "",
                    "project_name": projects.get(r.project_id) or (d.get("project_name") or ("(deleted project)" if r.project_id else "")),
                    "target_name": _audit_target_name(r, things), "created_at": r.created_at.isoformat()})
    return page_out(out, q.count(), page, n)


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
                out.append({"label": combo.get("provider", "?"), "voice": v.name, "error": brand.scrub(str(e)[:120])})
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
            results.append({"connector": name, "label": brand.label(name), "error": brand.scrub(str(e)[:150])})
            continue
        rel = st.key_of
        results.append({"connector": name, "label": brand.label(name), "device": r.device, "seconds": round(time.time() - t0, 2), "vocals_url": sign_url(rel(r.vocals), user.id),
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
