from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import page_out, paginate, rate_limit
from app.auth import provider as auth
from app.auth.provider import COOKIE, CurrentUser, current_user, require_roles
from app.core.config import get_settings
from app.core.errors import ApiError, not_found
from app.db.base import get_db
from app.models import AuthSession, Notification, User
from app.services.common import audit

router = APIRouter(tags=["auth"])
_fail: dict[str, list[float]] = {}


class LoginIn(BaseModel):
    email: str
    password: str


class UserIn(BaseModel):
    email: str
    name: str = ""
    password: str
    role: str = "linguist"


def user_out(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "active": u.active}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    import time

    ip = request.client.host if request.client else "?"
    now = time.time()
    hits = [t for t in _fail.get(ip, []) if t > now - 300]
    if len(hits) >= 20:
        raise ApiError(429, "Too many sign-in attempts from this device. Please wait a few minutes.", "rate_limited")
    try:
        s, u = auth.login(db, body.email, body.password)
    except ApiError:
        hits.append(now)
        _fail[ip] = hits
        db.commit()
        raise
    response.set_cookie(COOKIE, s.id, httponly=True, samesite="lax", secure=get_settings().cookie_secure,
                        max_age=get_settings().session_ttl_s, path="/")
    audit(db, u.id, "auth.login")
    return {"user": user_out(u), "csrf": s.csrf}


@router.post("/auth/logout")
def logout(request: Request, response: Response, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    sid = request.cookies.get(COOKIE)
    if sid:
        s = db.get(AuthSession, sid)
        if s:
            db.delete(s)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    return {"user": user_out(u), "csrf": user.csrf, "workspace_consent": get_settings().workspace_consent}


@router.get("/auth/keymap")
def get_keymap(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    return {"keymap": db.get(User, user.id).keymap or {}}


@router.put("/auth/keymap")
def put_keymap(body: dict, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    if len(str(body)) > 20000:
        raise ApiError(400, "That keymap is too large.", "too_large")
    db.get(User, user.id).keymap = body
    return {"ok": True}


# ---- admin: users -------------------------------------------------------------------------
@router.get("/admin/users")
def list_users(page: int = 1, page_size: int = 50, user: CurrentUser = Depends(require_roles("admin", "coordinator")), db: Session = Depends(get_db)):
    off, n = paginate(page, page_size)
    q = db.query(User).order_by(User.created_at)
    return page_out([user_out(u) for u in q.offset(off).limit(n)], q.count(), page, n)


@router.post("/admin/users")
def create_user(body: UserIn, user: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    if body.role not in auth.ROLES:
        raise ApiError(400, "Role must be admin, coordinator, linguist or viewer.", "bad_role")
    auth.check_password_strength(body.password)
    if db.query(User).filter_by(email=body.email.strip().lower()).first():
        raise ApiError(409, "A user with that email already exists.", "duplicate")
    u = User(email=body.email.strip().lower(), name=body.name, role=body.role, password_hash=auth.hash_password(body.password))
    db.add(u)
    db.flush()
    audit(db, user.id, "user.create", target=u.id, role=u.role)
    return user_out(u)


@router.patch("/admin/users/{uid}")
def update_user(uid: str, body: dict, user: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    u = db.get(User, uid) or (_ for _ in ()).throw(not_found("user"))
    if "role" in body:
        if body["role"] not in auth.ROLES:
            raise ApiError(400, "Role must be admin, coordinator, linguist or viewer.", "bad_role")
        u.role = body["role"]
    if "active" in body:
        u.active = bool(body["active"])
    if body.get("password"):
        auth.check_password_strength(body["password"])
        u.password_hash = auth.hash_password(body["password"])
    if "name" in body:
        u.name = str(body["name"])[:120]
    audit(db, user.id, "user.update", target=uid)
    return user_out(u)


# ---- notifications ------------------------------------------------------------------------
@router.get("/notifications")
def notifications(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    q = db.query(Notification).filter_by(user_id=user.id).order_by(Notification.created_at.desc()).limit(50)
    return {"items": [{"id": n.id, "text": n.text, "read": n.read, "project_id": n.project_id, "created_at": n.created_at.isoformat()} for n in q]}


@router.post("/notifications/read")
def read_all(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    db.query(Notification).filter_by(user_id=user.id, read=False).update({"read": True})
    return {"ok": True}


_ = rate_limit
