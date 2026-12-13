"""Admin dashboard sign-in (password + 2FA), sessions, security log and team management."""

import json
from datetime import timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.admin_log import AdminAction
from app.models.admin_security import AdminMfa, AdminRole, AdminSession, SecurityEvent
from app.models.user import User
from app.security import hash_password, verify_password
from app.services import admin_auth as aa
from app.services import totp
from app.services.admin_deps import AdminContext, require_perm
from app.services.admin_rbac import LABELS, ROLES, admin_password_problem, perms_for
from app.services.admin_stats import iso
from app.services.ip_log import pick_ip
from app.services.ratelimit import hit

router = APIRouter(prefix="/api/v1/admin", tags=["admin-auth"])

_dummy_hash: str | None = None


def _timing_hash() -> str:
    """A real hash to check against when the email does not exist, so both cases take the same time."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("not-a-real-password-just-for-timing")
    return _dummy_hash


def _who(request: Request) -> tuple[str, str]:
    ip = pick_ip(request.headers.get("x-forwarded-for"), request.client.host if request.client else None)
    return ip, (request.headers.get("user-agent") or "")[:255]


def _too_many(db, kind, **kw):
    aa.log_event(db, "locked", detail=kind, **kw)
    raise HTTPException(429, "Too many attempts. Please wait a few minutes and try again.")


def _session_payload(user: User, role: str, sess: AdminSession, token: str) -> dict:
    return {"status": "ok", "token": token, "username": user.username, "role": role,
            "role_label": LABELS[role], "perms": sorted(perms_for(role)),
            "expires_at": iso(sess.expires_at), "idle_minutes": aa.IDLE_MINUTES,
            "mfa_fresh_seconds": aa.FRESH_MFA_SECONDS}


def _audit(db: Session, admin: User, action: str, target: str | None, details: str = "") -> None:
    db.add(AdminAction(admin_id=admin.id, action=action, target_id=target, details=(details or "")[:255]))


# ================================================================= sign in
class LoginIn(BaseModel):
    email: str
    password: str
    code: str | None = None


@router.post("/auth/login")
def login(data: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip, ua = _who(request)
    email = (data.email or "").strip().lower()[:120]
    if not (hit(f"adm-ip:{ip}", 12, 600) and hit(f"adm-acct:{email}", 8, 600)):
        _too_many(db, "login rate limit", email=email, ip=ip, ua=ua)

    user = db.query(User).filter(User.email == email).first()
    pw_ok = verify_password(data.password or "", user.password_hash if user else _timing_hash())
    role = aa.role_of(db, user) if (user and pw_ok) else None
    if not (user and pw_ok) or role is None or user.is_banned:
        reason = "wrong password or unknown email" if not (user and pw_ok) else ("banned" if user.is_banned else "not an administrator")
        aa.log_event(db, "login_fail", user_id=user.id if user else None, email=email, ip=ip, ua=ua, detail=reason)
        raise HTTPException(401, "Invalid email or password")           # same message for every reason

    mfa = aa.get_mfa(db, user.id)
    if mfa is None or not mfa.enabled:
        return {"status": "enroll_required", "ticket": aa.make_ticket(user.id)}
    code = (data.code or "").strip()
    if not code:
        return {"status": "mfa_required"}
    if not hit(f"adm-mfa:{user.id}", 6, 300):
        _too_many(db, "2FA rate limit", user_id=user.id, email=email, ip=ip, ua=ua)
    kind = aa.check_second_factor(db, mfa, code)
    if kind is None:
        aa.log_event(db, "mfa_fail", user_id=user.id, email=email, ip=ip, ua=ua, detail="wrong 2FA code")
        raise HTTPException(401, "That code is not right. Try the newest code from your app.")

    new_ip = not aa.seen_ip_before(db, user.id, ip)
    sess, token = aa.create_session(db, user.id, ip, ua)
    aa.log_event(db, "login_ok", user_id=user.id, email=email, ip=ip, ua=ua, ok=True, detail="recovery code" if kind == "recovery" else "")
    if kind == "recovery":
        aa.log_event(db, "recovery_used", user_id=user.id, email=email, ip=ip, ua=ua, ok=True, detail="a recovery code was spent")
        aa.alert_email(user.email, "Zuno Admin: a recovery code was used",
                       f"A recovery code was used to sign in to your admin account from {ip}. If this was not you, ask a super admin to reset your 2FA now.")
    if new_ip:
        aa.log_event(db, "new_ip_login", user_id=user.id, email=email, ip=ip, ua=ua, ok=True, detail="first sign-in from this address")
        aa.alert_email(user.email, "Zuno Admin: sign-in from a new address",
                       f"Your admin account signed in from a new address: {ip}. If this was not you, ask a super admin to end your sessions and reset your 2FA.")
    out = _session_payload(user, role, sess, token)
    weak = admin_password_problem(data.password or "")
    if weak:                                  # allowed (so nobody gets locked out) but flagged until they change it
        aa.log_event(db, "weak_password", user_id=user.id, email=email, ip=ip, ua=ua, detail=weak)
    out["password_warning"] = weak or ""
    return out


# ================================================================= first-time 2FA setup
class TicketIn(BaseModel):
    ticket: str


class FinishIn(BaseModel):
    ticket: str
    code: str


def _ticket_user(db: Session, ticket: str) -> User:
    try:
        uid = aa.decode_ticket(ticket)["sub"]
    except jwt.PyJWTError:
        raise HTTPException(401, "Setup link expired. Sign in again.")
    user = db.get(User, uid)
    if user is None or user.is_banned or aa.role_of(db, user) is None:
        raise HTTPException(401, "Setup link expired. Sign in again.")
    return user


@router.post("/auth/enroll/start")
def enroll_start(data: TicketIn, db: Session = Depends(get_db)):
    user = _ticket_user(db, data.ticket)
    mfa = aa.get_mfa(db, user.id)
    if mfa is None:
        mfa = AdminMfa(user_id=user.id, enabled=False, version=1)
        db.add(mfa)
        db.commit()
    if mfa.enabled:
        raise HTTPException(400, "Two-factor is already set up for this account.")
    secret = aa.secret_for(mfa)
    return {"secret": totp.b32(secret), "otpauth_uri": totp.otpauth_uri(secret, user.email), "account": user.email}


@router.post("/auth/enroll/finish")
def enroll_finish(data: FinishIn, request: Request, db: Session = Depends(get_db)):
    ip, ua = _who(request)
    user = _ticket_user(db, data.ticket)
    if not hit(f"adm-enroll:{user.id}", 8, 600):
        _too_many(db, "enrol rate limit", user_id=user.id, ip=ip, ua=ua)
    mfa = aa.get_mfa(db, user.id)
    if mfa is None or mfa.enabled:
        raise HTTPException(400, "Start the setup again.")
    step = totp.verify(aa.secret_for(mfa), data.code)
    if step is None:
        aa.log_event(db, "mfa_fail", user_id=user.id, email=user.email, ip=ip, ua=ua, detail="wrong code during setup")
        raise HTTPException(401, "That code is not right. Check the time on your phone and try the newest code.")
    codes = totp.new_recovery_codes()
    mfa.enabled = True
    mfa.last_step = step
    mfa.recovery_json = json.dumps([totp.hash_recovery(settings.SECRET_KEY, user.id, c) for c in codes])
    mfa.enrolled_at = aa._now()
    db.commit()
    role = aa.role_of(db, user)
    sess, token = aa.create_session(db, user.id, ip, ua)
    aa.log_event(db, "mfa_enrolled", user_id=user.id, email=user.email, ip=ip, ua=ua, ok=True, detail="two-factor turned on")
    aa.log_event(db, "login_ok", user_id=user.id, email=user.email, ip=ip, ua=ua, ok=True, detail="after setting up 2FA")
    out = _session_payload(user, role, sess, token)
    out["recovery_codes"] = codes          # shown ONCE; only hashes are kept
    return out


# ================================================================= current session
@router.get("/auth/me")
def me(ctx: AdminContext = Depends(require_perm("sessions.own"))):
    s = ctx.session
    now = aa._now()
    fresh_left = max(0, int(aa.FRESH_MFA_SECONDS - (now - aa.aware(s.mfa_at)).total_seconds())) if (s and s.mfa_at) else 0
    return {"username": ctx.user.username, "role": ctx.role, "role_label": LABELS[ctx.role], "perms": sorted(ctx.perms),
            "expires_at": iso(s.expires_at) if s else None, "mfa_fresh_seconds_left": fresh_left}


class CodeIn(BaseModel):
    code: str


@router.post("/auth/step-up")
def step_up(data: CodeIn, request: Request, ctx: AdminContext = Depends(require_perm("sessions.own")),
            db: Session = Depends(get_db)):
    """Prove a fresh 2FA code before a sensitive action (ban, verification decision, team changes)."""
    ip, ua = _who(request)
    mfa = aa.get_mfa(db, ctx.user.id)
    if ctx.session is None or mfa is None or not mfa.enabled:
        raise HTTPException(400, "Two-factor is not set up.")
    if not hit(f"adm-mfa:{ctx.user.id}", 6, 300):
        _too_many(db, "2FA rate limit", user_id=ctx.user.id, ip=ip, ua=ua)
    kind = aa.check_second_factor(db, mfa, data.code)
    if kind is None:
        aa.log_event(db, "mfa_fail", user_id=ctx.user.id, ip=ip, ua=ua, detail="wrong code at confirmation")
        raise HTTPException(401, "That code is not right. Wait for the next code in your app and try again.")
    ctx.session.mfa_at = aa._now()
    db.commit()
    aa.log_event(db, "step_up_ok", user_id=ctx.user.id, ip=ip, ua=ua, ok=True)
    return {"ok": True, "mfa_fresh_seconds": aa.FRESH_MFA_SECONDS}


@router.post("/auth/logout")
def logout(ctx: AdminContext = Depends(require_perm("sessions.own")), db: Session = Depends(get_db)):
    if ctx.session is not None:
        aa.revoke_session(db, ctx.session, "signed out")
    return {"ok": True}


# ================================================================= sessions
@router.get("/auth/sessions")
def sessions(all: bool = False, ctx: AdminContext = Depends(require_perm("sessions.own")), db: Session = Depends(get_db)):
    if all and not ctx.has("sessions.manage_all"):
        raise HTTPException(403, "You don't have permission to do that.")
    q = db.query(AdminSession).filter(AdminSession.revoked_at.is_(None), AdminSession.expires_at > aa._now())
    if not all:
        q = q.filter(AdminSession.user_id == ctx.user.id)
    rows = q.order_by(AdminSession.last_seen_at.desc()).limit(100).all()
    names = {u.id: u.username for u in db.query(User).filter(User.id.in_({r.user_id for r in rows})).all()} if rows else {}
    return [{"id": r.id, "user": names.get(r.user_id, "?"), "ip": r.ip, "user_agent": r.user_agent,
             "created_at": iso(r.created_at), "last_seen_at": iso(r.last_seen_at),
             "current": bool(ctx.session and r.id == ctx.session.id)} for r in rows]


@router.post("/auth/sessions/{session_id}/revoke")
def revoke(session_id: str, ctx: AdminContext = Depends(require_perm("sessions.own", fresh=True)), db: Session = Depends(get_db)):
    sess = db.get(AdminSession, session_id)
    if sess is None:
        raise HTTPException(404, "Session not found")
    if sess.user_id != ctx.user.id and not ctx.has("sessions.manage_all"):
        raise HTTPException(403, "You don't have permission to do that.")
    aa.revoke_session(db, sess, "ended by " + ctx.user.username)
    _audit(db, ctx.user, "session_revoke", sess.user_id, f"session {session_id[:8]}")
    db.commit()
    return {"ok": True}


# ================================================================= security log
@router.get("/security/events")
def security_events(limit: int = Query(100, ge=1, le=300), kind: str = "",
                    ctx: AdminContext = Depends(require_perm("security.read")), db: Session = Depends(get_db)):
    q = db.query(SecurityEvent)
    if kind:
        q = q.filter(SecurityEvent.kind == kind)
    rows = q.order_by(SecurityEvent.created_at.desc()).limit(limit).all()
    return [{"kind": r.kind, "email": r.email, "ip": r.ip, "user_agent": r.user_agent, "ok": r.ok,
             "detail": r.detail, "at": iso(r.created_at)} for r in rows]


# ================================================================= team (super admin only)
def _admin_rows(db: Session) -> list[User]:
    return db.query(User).filter(User.role == "admin").order_by(User.username).all()


def _super_count(db: Session) -> int:
    return sum(1 for u in _admin_rows(db) if aa.role_of(db, u) == "super_admin")


@router.get("/team")
def team(ctx: AdminContext = Depends(require_perm("admins.manage")), db: Session = Depends(get_db)):
    out = []
    for u in _admin_rows(db):
        mfa = aa.get_mfa(db, u.id)
        last = (db.query(SecurityEvent.created_at).filter(SecurityEvent.user_id == u.id, SecurityEvent.kind == "login_ok")
                .order_by(SecurityEvent.created_at.desc()).first())
        out.append({"id": u.id, "username": u.username, "email": u.email, "role": aa.role_of(db, u),
                    "mfa_enabled": bool(mfa and mfa.enabled), "last_login": iso(last[0]) if last else None,
                    "is_you": u.id == ctx.user.id})
    return {"admins": out, "roles": [{"key": r, "label": LABELS[r]} for r in ROLES]}


class AddIn(BaseModel):
    username: str
    role: str = "support"


class RoleIn(BaseModel):
    role: str


def _set_role(db: Session, user: User, role: str) -> None:
    row = db.get(AdminRole, user.id)
    if row is None:
        db.add(AdminRole(user_id=user.id, role=role))
    else:
        row.role = role


@router.post("/team/add")
def team_add(data: AddIn, ctx: AdminContext = Depends(require_perm("admins.manage", fresh=True)), db: Session = Depends(get_db)):
    if data.role not in ROLES:
        raise HTTPException(400, "Unknown role.")
    user = db.query(User).filter(User.username == (data.username or "").strip()).first()
    if user is None:
        raise HTTPException(404, "No account with that username.")
    if user.role == "admin":
        raise HTTPException(400, "That account is already an admin.")
    user.role = "admin"
    _set_role(db, user, data.role)
    _audit(db, ctx.user, "admin_add", user.id, f"{user.username} as {data.role}")
    db.commit()
    aa.log_event(db, "admin_added", user_id=user.id, ok=True, detail=f"by {ctx.user.username} as {data.role}")
    return {"ok": True}


@router.post("/team/{user_id}/role")
def team_role(user_id: str, data: RoleIn, ctx: AdminContext = Depends(require_perm("admins.manage", fresh=True)), db: Session = Depends(get_db)):
    if data.role not in ROLES:
        raise HTTPException(400, "Unknown role.")
    user = db.get(User, user_id)
    if user is None or user.role != "admin":
        raise HTTPException(404, "Admin not found.")
    if aa.role_of(db, user) == "super_admin" and data.role != "super_admin" and _super_count(db) <= 1:
        raise HTTPException(400, "There must always be at least one super admin.")
    _set_role(db, user, data.role)
    aa.revoke_all_sessions(db, user.id, "role changed")          # they sign in again with the new rights
    _audit(db, ctx.user, "role_change", user.id, f"{user.username} -> {data.role}")
    db.commit()
    aa.log_event(db, "role_changed", user_id=user.id, ok=True, detail=f"by {ctx.user.username} -> {data.role}")
    return {"ok": True}


@router.post("/team/{user_id}/remove")
def team_remove(user_id: str, ctx: AdminContext = Depends(require_perm("admins.manage", fresh=True)), db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user is None or user.role != "admin":
        raise HTTPException(404, "Admin not found.")
    if user.id == ctx.user.id:
        raise HTTPException(400, "You cannot remove yourself.")
    if aa.role_of(db, user) == "super_admin" and _super_count(db) <= 1:
        raise HTTPException(400, "There must always be at least one super admin.")
    user.role = "user"
    row = db.get(AdminRole, user.id)
    if row is not None:
        db.delete(row)
    aa.revoke_all_sessions(db, user.id, "admin removed")
    _audit(db, ctx.user, "admin_remove", user.id, user.username)
    db.commit()
    aa.log_event(db, "admin_removed", user_id=user.id, ok=True, detail=f"by {ctx.user.username}")
    return {"ok": True}


@router.post("/team/{user_id}/reset-mfa")
def team_reset_mfa(user_id: str, ctx: AdminContext = Depends(require_perm("admins.manage", fresh=True)), db: Session = Depends(get_db)):
    """For a lost phone: they must set up two-factor again at their next sign-in."""
    user = db.get(User, user_id)
    if user is None or user.role != "admin":
        raise HTTPException(404, "Admin not found.")
    mfa = aa.get_mfa(db, user.id)
    if mfa is None:
        raise HTTPException(400, "Two-factor was never set up for this admin.")
    mfa.enabled, mfa.version, mfa.last_step, mfa.recovery_json = False, mfa.version + 1, 0, "[]"
    aa.revoke_all_sessions(db, user.id, "2FA reset")
    _audit(db, ctx.user, "mfa_reset", user.id, user.username)
    db.commit()
    aa.log_event(db, "mfa_reset", user_id=user.id, ok=True, detail=f"by {ctx.user.username}")
    aa.alert_email(user.email, "Zuno Admin: your two-factor was reset",
                   f"A super admin ({ctx.user.username}) reset the two-factor protection of your admin account. You will set it up again at your next sign-in.")
    return {"ok": True}
