"""FastAPI dependencies that protect admin routes. Every admin route must use require_perm(...)."""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.admin_security import AdminSession
from app.models.user import User
from app.security import decode_token
from app.services import admin_auth as aa
from app.services.admin_rbac import perms_for
from app.services.ip_log import pick_ip
from app.services.token_guard import token_ok

bearer = HTTPBearer(auto_error=False)


class AdminContext:
    def __init__(self, user: User, role: str, session: AdminSession | None):
        self.user, self.role, self.session = user, role, session
        self.perms = perms_for(role)

    def has(self, perm: str) -> bool:
        return perm in self.perms

    def require_fresh(self) -> None:
        """Sensitive actions need a 2FA code from the last 10 minutes (dashboard sessions only)."""
        if self.session is not None and not aa.mfa_is_fresh(self.session.mfa_at, aa._now()):
            raise HTTPException(403, "mfa_required")


def _from_session(db: Session, payload: dict) -> AdminContext:
    sess = db.get(AdminSession, payload["sid"])
    if sess is None or sess.user_id != payload["sub"]:
        raise HTTPException(401, "Session not found. Please sign in again.")
    now = aa._now()
    problem = aa.session_problem(sess.revoked_at, sess.expires_at, sess.last_seen_at, now)
    if problem:
        raise HTTPException(401, problem)
    user = db.get(User, sess.user_id)
    if user is None or user.is_banned:
        raise HTTPException(401, "Account not available.")
    role = aa.role_of(db, user)
    if role is None:
        aa.revoke_session(db, sess, "no longer admin")
        raise HTTPException(401, "This account is not an administrator.")
    if (now - aa.aware(sess.last_seen_at)).total_seconds() > aa.TOUCH_EVERY_SECONDS:
        sess.last_seen_at = now
        db.commit()
    return AdminContext(user, role, sess)


def _from_app_token(db: Session, token: str) -> AdminContext:
    payload = decode_token(token)                        # a normal login token
    user = db.get(User, payload.get("sub"))
    if user is None or user.is_banned or not token_ok(db, user.id, payload.get("iat")):
        raise HTTPException(401, "Invalid token")
    role = aa.role_of(db, user)
    if role is None:
        raise HTTPException(403, "Admin only")
    return AdminContext(user, role, None)


def _resolve(db: Session, creds, allow_app_token: bool) -> AdminContext:
    if not creds or not creds.credentials:
        raise HTTPException(401, "Not authenticated")
    token = creds.credentials
    try:
        return _from_session(db, aa.decode_session_token(token))
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Your session expired. Please sign in again.")
    except jwt.PyJWTError:
        pass                                             # not a dashboard token
    if allow_app_token and settings.ADMIN_APP_TOKEN_ACCESS:
        try:
            return _from_app_token(db, token)
        except jwt.PyJWTError:
            raise HTTPException(401, "Invalid token")
    raise HTTPException(401, "Please sign in to the admin dashboard.")


def require_perm(perm: str, *, fresh: bool = False, allow_app_token: bool = False):
    """Dependency: signed-in admin whose ROLE has `perm`. fresh=True also needs a recent 2FA code.
    allow_app_token=True lets the Flutter app's own admin screen keep working (verification only)."""
    def dep(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer),
            db: Session = Depends(get_db)) -> AdminContext:
        ctx = _resolve(db, creds, allow_app_token)
        if not ctx.has(perm):
            ip = pick_ip(request.headers.get("x-forwarded-for"), request.client.host if request.client else None)
            aa.log_event(db, "forbidden", user_id=ctx.user.id, ip=ip,
                         detail=f"{perm} {request.method} {request.url.path}")
            raise HTTPException(403, "You don't have permission to do that.")
        if fresh:
            ctx.require_fresh()
        return ctx
    return dep


def require_perm_user(perm: str, **kw):
    """Same as require_perm, but hands the route a plain User (drop-in for older routes)."""
    inner = require_perm(perm, **kw)

    def dep(ctx: AdminContext = Depends(inner)) -> User:
        return ctx.user
    return dep
