"""Admin sign-in, sessions, two-factor and the security log. Kept separate from normal user login:
admin tokens use another signing key and another audience, so a normal login token can never open the
dashboard and a dashboard token can never be used as a normal login."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy.orm import Session

from app.config import settings
from app.models.admin_security import AdminMfa, AdminRole, AdminSession, SecurityEvent
from app.models.user import User
from app.services import totp
from app.services.admin_rbac import resolve_role

logger = logging.getLogger(__name__)

IDLE_MINUTES = 30            # no activity for this long -> signed out
ABSOLUTE_HOURS = 8           # even an active session ends after this
FRESH_MFA_SECONDS = 600      # sensitive actions need a 2FA code from the last 10 minutes
TICKET_MINUTES = 10
TOUCH_EVERY_SECONDS = 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _signing_key() -> str:
    """A separate key just for admin tokens (derived from SECRET_KEY)."""
    return hmac.new(settings.SECRET_KEY.encode(), b"admin-session-signing-key", hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ tokens
def make_session_token(session_id: str, user_id: str, expires_at: datetime) -> str:
    return jwt.encode({"sub": user_id, "sid": session_id, "aud": "admin", "exp": expires_at, "iat": _now()},
                      _signing_key(), algorithm="HS256")


def decode_session_token(token: str) -> dict:
    return jwt.decode(token, _signing_key(), algorithms=["HS256"], audience="admin",
                      options={"require": ["exp", "sub", "sid", "aud"]}, leeway=10)


def make_ticket(user_id: str) -> str:
    """Short-lived proof "this person just typed the right password", used only to enrol 2FA."""
    return jwt.encode({"sub": user_id, "aud": "admin-enroll", "exp": _now() + timedelta(minutes=TICKET_MINUTES), "iat": _now()},
                      _signing_key(), algorithm="HS256")


def decode_ticket(token: str) -> dict:
    return jwt.decode(token, _signing_key(), algorithms=["HS256"], audience="admin-enroll",
                      options={"require": ["exp", "sub", "aud"]}, leeway=10)


# ------------------------------------------------------------------ pure rules
def session_problem(revoked_at, expires_at, last_seen_at, now: datetime) -> str | None:
    """Why a session can no longer be used (None = it is fine)."""
    if revoked_at is not None:
        return "Your session was ended. Please sign in again."
    if now >= aware(expires_at):
        return "Your session expired. Please sign in again."
    if now - aware(last_seen_at) > timedelta(minutes=IDLE_MINUTES):
        return "You were signed out after a period of inactivity."
    return None


def mfa_is_fresh(mfa_at: datetime | None, now: datetime) -> bool:
    return mfa_at is not None and (now - aware(mfa_at)).total_seconds() <= FRESH_MFA_SECONDS


# ------------------------------------------------------------------ roles / mfa
def role_of(db: Session, user: User) -> str | None:
    row = db.get(AdminRole, user.id)
    return resolve_role(row.role if row else None, user.username, user.role == "admin", settings.admin_usernames)


def get_mfa(db: Session, user_id: str) -> AdminMfa | None:
    return db.get(AdminMfa, user_id)


def secret_for(mfa: AdminMfa) -> bytes:
    return totp.derive_secret(settings.SECRET_KEY, mfa.user_id, mfa.version)


def check_second_factor(db: Session, mfa: AdminMfa, code: str) -> str | None:
    """'totp', 'recovery' or None. Spends the code so it cannot be reused."""
    step = totp.verify(secret_for(mfa), code, last_used_step=mfa.last_step or None)
    if step is not None:
        mfa.last_step = step
        db.commit()
        return "totp"
    try:
        hashes = json.loads(mfa.recovery_json or "[]")
    except ValueError:
        hashes = []
    left = totp.use_recovery(settings.SECRET_KEY, mfa.user_id, code, hashes)
    if left is not None:
        mfa.recovery_json = json.dumps(left)
        db.commit()
        return "recovery"
    return None


# ------------------------------------------------------------------ sessions
def create_session(db: Session, user_id: str, ip: str, user_agent: str) -> tuple[AdminSession, str]:
    now = _now()
    sess = AdminSession(user_id=user_id, created_at=now, last_seen_at=now, mfa_at=now,
                        expires_at=now + timedelta(hours=ABSOLUTE_HOURS), ip=ip[:64], user_agent=(user_agent or "")[:255])
    db.add(sess)
    db.commit()
    return sess, make_session_token(sess.id, user_id, sess.expires_at)


def revoke_session(db: Session, sess: AdminSession, reason: str) -> None:
    if sess.revoked_at is None:
        sess.revoked_at = _now()
        sess.revoked_reason = reason[:40]
        db.commit()


def revoke_all_sessions(db: Session, user_id: str, reason: str) -> int:
    rows = db.query(AdminSession).filter(AdminSession.user_id == user_id, AdminSession.revoked_at.is_(None)).all()
    for s in rows:
        s.revoked_at = _now()
        s.revoked_reason = reason[:40]
    db.commit()
    return len(rows)


# ------------------------------------------------------------------ log + alerts
def log_event(db: Session, kind: str, *, user_id: str | None = None, email: str = "", ip: str = "",
              ua: str = "", ok: bool = False, detail: str = "") -> None:
    try:
        db.add(SecurityEvent(kind=kind, user_id=user_id, email=(email or "")[:120], ip=(ip or "")[:64],
                             user_agent=(ua or "")[:255], ok=ok, detail=(detail or "")[:255]))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("security event not saved")


def seen_ip_before(db: Session, user_id: str, ip: str) -> bool:
    return db.query(SecurityEvent.id).filter(SecurityEvent.user_id == user_id, SecurityEvent.kind == "login_ok",
                                             SecurityEvent.ip == ip).first() is not None


def alert_email(to: str, subject: str, text: str) -> None:
    """Best-effort email to the admin themselves (never blocks or breaks a login)."""
    def _send():
        try:
            from app.services.mailer import send_email
            send_email(to, subject, text)
        except Exception:
            logger.exception("admin alert email failed")
    threading.Thread(target=_send, daemon=True).start()
