"""AuthProvider interface + local implementation (argon2id, cookie sessions, CSRF, lockout).

Noun integration: implement AuthProvider.authenticate() against Noun's session validation.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ApiError, forbidden
from app.db.base import get_db
from app.models import AuthSession, Project, ProjectMember, User
from app.models.core import now

COOKIE = "nd_session"
ROLES = ("admin", "coordinator", "linguist", "viewer")
SAFE = {"GET", "HEAD", "OPTIONS"}
_ph = PasswordHasher()


@dataclass(frozen=True)
class CurrentUser:
    id: str
    email: str
    role: str
    name: str = ""
    csrf: str = ""


class AuthProvider(Protocol):
    def authenticate(self, request: Request, db: Session) -> CurrentUser | None: ...


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(h: str, pw: str) -> bool:
    try:
        return _ph.verify(h, pw)
    except (VerifyMismatchError, InvalidHashError):
        return False


def check_password_strength(pw: str) -> None:
    if len(pw) < 10 or pw.lower() == pw or not any(c.isdigit() for c in pw):
        raise ApiError(400, "Choose a password with at least 10 characters, a capital letter and a number.", "weak_password")


class LocalAuthProvider:
    def authenticate(self, request: Request, db: Session) -> CurrentUser | None:
        sid = request.cookies.get(COOKIE)
        if not sid:
            return None
        s = db.get(AuthSession, sid)
        if not s or s.expires_at < now():
            return None
        u = db.get(User, s.user_id)
        if not u or not u.active:
            return None
        return CurrentUser(u.id, u.email, u.role, u.name, s.csrf)


_provider: AuthProvider = LocalAuthProvider()


def set_auth_provider(p: AuthProvider) -> None:
    global _provider
    _provider = p


def login(db: Session, email: str, password: str) -> tuple[AuthSession, User]:
    cfg = get_settings()
    u = db.query(User).filter(User.email == email.strip().lower()).one_or_none()
    if u and u.locked_until and u.locked_until > now():
        raise ApiError(429, "Too many failed attempts. Please wait a few minutes and try again.", "locked")
    if not u or not u.active or not verify_password(u.password_hash, password):
        if u:
            u.failed_logins += 1
            if u.failed_logins >= cfg.lockout_attempts:
                u.locked_until = now() + timedelta(seconds=cfg.lockout_window_s)
                u.failed_logins = 0
            db.commit()
        raise ApiError(401, "That email or password is not correct.", "bad_credentials")
    u.failed_logins = 0
    s = AuthSession(id=secrets.token_urlsafe(32), user_id=u.id, csrf=secrets.token_urlsafe(24),
                    expires_at=now() + timedelta(seconds=cfg.session_ttl_s))
    db.add(s)
    db.commit()
    return s, u


def current_user(request: Request, db: Session = Depends(get_db)) -> CurrentUser:
    u = _provider.authenticate(request, db)
    if not u:
        raise ApiError(401, "Please sign in to continue.", "unauthenticated")
    if request.method not in SAFE and u.csrf and request.headers.get("x-csrf-token") != u.csrf:
        raise ApiError(403, "Your session check failed. Reload the page and try again.", "csrf")
    return u


def role_at_least(user: CurrentUser, *roles: str) -> None:
    if user.role not in roles:
        raise forbidden()


def require_roles(*roles: str):
    def dep(user: CurrentUser = Depends(current_user)) -> CurrentUser:
        role_at_least(user, *roles)
        return user

    return dep


@dataclass
class Access:
    project: Project
    user: CurrentUser
    role: str  # effective role in this project
    scope: dict

    @property
    def can_edit_all(self) -> bool:
        return self.role in ("admin", "coordinator")

    def require_manage(self) -> None:
        if not self.can_edit_all:
            raise forbidden("Only a coordinator can do that.")

    def require_write(self) -> None:
        if self.role in ("viewer",):
            raise forbidden("You have view-only access to this project.")

    def segment_allowed(self, seg) -> bool:
        if self.can_edit_all:
            return True
        sc = self.scope or {}
        if seg.assigned_to and seg.assigned_to == self.user.id:
            return True
        if sc.get("speaker_ids") and seg.speaker_id in sc["speaker_ids"]:
            return True
        if "start_ms" in sc and sc["start_ms"] <= seg.start_ms <= sc.get("end_ms", 10**12):
            return True
        return bool(sc.get("all"))


def project_access(db: Session, user: CurrentUser, project_id: str) -> Access:
    """The one central per-object project check. 404 (not 403) for strangers to avoid leaking existence."""
    p = db.get(Project, project_id)
    if not p:
        raise ApiError(404, "That project was not found.", "not_found")
    if user.role == "admin":
        return Access(p, user, "admin", {})
    m = db.query(ProjectMember).filter_by(project_id=project_id, user_id=user.id).one_or_none()
    if p.owner_id == user.id and user.role in ("coordinator",):
        return Access(p, user, "coordinator", {})
    if not m:
        raise ApiError(404, "That project was not found.", "not_found")
    role = m.role if m.role in ROLES else "viewer"
    if user.role == "viewer":
        role = "viewer"
    return Access(p, user, role, m.scope or {})


def get_access(project_id: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)) -> Access:
    return project_access(db, user, project_id)
