"""Admin dashboard API. EVERY route needs an administrator account (role == "admin").

The dashboard page itself is frontend/admin.html (served at /admin). Verification
requests and reports reuse the existing admin routes:
  /api/v1/verification/admin/...      /api/v1/safety/admin/reports...
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.countries import COUNTRIES
from app.database import get_db
from app.models.admin_log import AdminAction, LoginEvent
from app.models.premium import PremiumSubscription
from app.models.safety import UserReport
from app.models.user import Profile, User
from app.models.verification import VerificationApplication as VApp
from app.services.admin_stats import clamp_paging, day_series, iso, like_pattern
from app.services.admin_deps import AdminContext, require_perm
from app.services.admin_rbac import mask_email
from app.services.premium import premium_bulk
from app.ws.dm import dm_hub

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _active_premium_ids():
    return select(PremiumSubscription.user_id).where(
        PremiumSubscription.status == "active", PremiumSubscription.expires_at > _now())


def _verified_ids():
    return select(VApp.user_id).where(VApp.status == "approved")


def _cname(code: str) -> str:
    return COUNTRIES.get((code or "").upper(), "") if code else ""


# --------------------------------------------------------------------- overview
@router.get("/overview")
def overview(db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("overview.read"))):
    total = db.query(func.count(User.id)).scalar() or 0
    banned = db.query(func.count(User.id)).filter(User.is_banned.is_(True)).scalar() or 0
    premium = (db.query(func.count(func.distinct(PremiumSubscription.user_id)))
               .filter(PremiumSubscription.status == "active", PremiumSubscription.expires_at > _now()).scalar() or 0)
    verified = db.query(func.count(func.distinct(VApp.user_id))).filter(VApp.status == "approved").scalar() or 0
    pending_verification = db.query(func.count(VApp.id)).filter(VApp.status == "under_review").scalar() or 0
    open_reports = db.query(func.count(UserReport.id)).filter(UserReport.status == "open").scalar() or 0
    reported_accounts = (db.query(func.count(func.distinct(UserReport.reported_user_id)))
                         .filter(UserReport.status == "open", UserReport.reported_user_id.isnot(None)).scalar() or 0)

    since = _now() - timedelta(days=14)
    stamps = [r[0] for r in db.query(User.created_at).filter(User.created_at >= since).all()]
    series = day_series(stamps, 14)
    countries = (db.query(Profile.country, func.count(Profile.user_id))
                 .group_by(Profile.country).order_by(func.count(Profile.user_id).desc()).limit(8).all())
    return {
        "users": {"total": total, "premium": premium, "free": max(total - premium, 0), "verified": verified,
                  "banned": banned, "online_now": len(dm_hub.active_connections)},
        "queues": {"pending_verification": pending_verification, "open_reports": open_reports,
                   "reported_accounts": reported_accounts},
        "signups": {"today": series[-1]["count"], "last_7_days": sum(d["count"] for d in series[-7:]), "series": series},
        "countries": [{"code": c or "", "name": _cname(c) or "Not set", "count": n} for c, n in countries],
    }


# ------------------------------------------------------------------------ users
def _user_row(u: User, prem: dict, verified: set, ip: dict, reports: dict) -> dict:
    p = u.profile
    code = (p.country if p else "") or ""
    last_ip = ip.get(u.id)
    return {
        "id": u.id, "username": u.username, "email": u.email, "role": u.role,
        "country": code, "country_name": _cname(code),
        "created_at": iso(u.created_at), "last_seen": iso(p.last_seen if p else None),
        "is_premium": bool(prem.get(u.id)), "is_verified": u.id in verified, "is_banned": bool(u.is_banned),
        "ip": last_ip[0] if last_ip else None, "ip_at": iso(last_ip[1]) if last_ip else None,
        "open_reports": reports.get(u.id, 0),
        "level": p.level if p else 1, "coins": p.tokens_cached if p else 0,
    }


def _last_ips(db: Session, ids: list[str]) -> dict:
    out: dict = {}
    if not ids:
        return out
    rows = (db.query(LoginEvent.user_id, LoginEvent.ip, LoginEvent.created_at)
            .filter(LoginEvent.user_id.in_(ids)).order_by(LoginEvent.created_at.desc()).all())
    for uid, ip, at in rows:
        out.setdefault(uid, (ip, at))
    return out


@router.get("/users")
def users(q: str = "", filter: str = "all", page: int = 1, limit: int = 25,
          db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("users.read"))):
    page, limit = clamp_paging(page, limit)
    sensitive = ctx.has("users.read_sensitive")
    qry = db.query(User)
    pat = like_pattern(q)
    if pat:
        # Roles that may not see email addresses must not be able to search by email either
        # (they could otherwise guess an address letter by letter).
        qry = qry.filter(User.username.ilike(pat) | User.email.ilike(pat)) if sensitive else qry.filter(User.username.ilike(pat))
    if filter == "banned":
        qry = qry.filter(User.is_banned.is_(True))
    elif filter == "premium":
        qry = qry.filter(User.id.in_(_active_premium_ids()))
    elif filter == "free":
        qry = qry.filter(~User.id.in_(_active_premium_ids()))
    elif filter == "verified":
        qry = qry.filter(User.id.in_(_verified_ids()))
    elif filter == "admin":
        qry = qry.filter(User.role == "admin")
    total = qry.count()
    rows = qry.order_by(User.created_at.desc()).offset((page - 1) * limit).limit(limit).all()
    ids = [u.id for u in rows]
    prem = premium_bulk(db, ids)
    verified = {r[0] for r in db.query(VApp.user_id).filter(VApp.user_id.in_(ids), VApp.status == "approved").all()} if ids else set()
    reports = dict(db.query(UserReport.reported_user_id, func.count(UserReport.id))
                   .filter(UserReport.reported_user_id.in_(ids), UserReport.status == "open")
                   .group_by(UserReport.reported_user_id).all()) if ids else {}
    ip = _last_ips(db, ids) if sensitive else {}
    out = [_user_row(u, prem, verified, ip, reports) for u in rows]
    if not sensitive:
        for r in out:
            r["email"] = mask_email(r["email"])
    return {"total": total, "page": page, "limit": limit, "users": out}


@router.get("/users/{user_id}")
def user_detail(user_id: str, db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("users.read"))):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    prem = premium_bulk(db, [u.id])
    verified = {u.id} if db.query(VApp.id).filter(VApp.user_id == u.id, VApp.status == "approved").first() else set()
    reports_open = db.query(func.count(UserReport.id)).filter(UserReport.reported_user_id == u.id, UserReport.status == "open").scalar() or 0
    sensitive = ctx.has("users.read_sensitive")
    row = _user_row(u, prem, verified, _last_ips(db, [u.id]) if sensitive else {}, {u.id: reports_open})
    events = (db.query(LoginEvent).filter(LoginEvent.user_id == u.id)
              .order_by(LoginEvent.created_at.desc()).limit(40).all())
    sub = (db.query(PremiumSubscription).filter(PremiumSubscription.user_id == u.id, PremiumSubscription.status == "active")
           .order_by(PremiumSubscription.expires_at.desc()).first())
    against = (db.query(UserReport).filter(UserReport.reported_user_id == u.id)
               .order_by(UserReport.created_at.desc()).limit(15).all())
    names = {x.id: x.username for x in db.query(User).filter(User.id.in_({r.reporter_id for r in against})).all()} if against else {}
    latest_app = db.query(VApp).filter(VApp.user_id == u.id).order_by(VApp.created_at.desc()).first()
    row.update({
        "bio": (u.profile.bio if u.profile else "") or "",
        "premium_expires_at": iso(sub.expires_at) if sub else None,
        "premium_plan": sub.plan if sub else None,
        "verification_status": latest_app.status if latest_app else "not_applied",
        "reports_filed": db.query(func.count(UserReport.id)).filter(UserReport.reporter_id == u.id).scalar() or 0,
        "distinct_ips": len({e.ip for e in events}),
        "ip_history": [{"ip": e.ip, "forwarded": e.forwarded, "user_agent": e.user_agent, "event": e.event,
                        "at": iso(e.created_at)} for e in events] if sensitive else [],
        "reports": [{"id": r.id, "reason": r.reason, "details": r.details, "status": r.status,
                     "target_type": r.target_type, "reporter": names.get(r.reporter_id),
                     "at": iso(r.created_at)} for r in against],
    })
    if not sensitive:
        row["email"] = mask_email(row["email"])
        row["distinct_ips"] = 0
    if not ctx.has("reports.read"):
        row["reports"] = []
    return row


class BanIn(BaseModel):
    reason: str = ""


def _log(db: Session, admin: User, action: str, target: str | None, details: str = "") -> None:
    db.add(AdminAction(admin_id=admin.id, action=action, target_id=target, details=(details or "")[:255]))


@router.post("/users/{user_id}/ban")
async def ban_user(user_id: str, data: BanIn, db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("users.ban", fresh=True))):
    admin = ctx.user
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == admin.id:
        raise HTTPException(400, "You cannot ban yourself.")
    if target.role == "admin":
        raise HTTPException(403, "You cannot ban another administrator.")
    target.is_banned = True
    _log(db, admin, "ban", target.id, data.reason)
    db.commit()
    for ws in list(dm_hub.active_connections.get(target.id, [])):      # cut their live chat right away
        try:
            await ws.close(code=1008)
        except Exception:
            pass
    return {"ok": True}


@router.post("/users/{user_id}/unban")
def unban_user(user_id: str, data: BanIn, db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("users.ban", fresh=True))):
    admin = ctx.user
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    target.is_banned = False
    _log(db, admin, "unban", target.id, data.reason)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------- reports
@router.get("/reported-accounts")
def reported_accounts(db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("reports.read"))):
    """Accounts with open reports, the most reported first."""
    rows = (db.query(UserReport.reported_user_id, func.count(UserReport.id), func.max(UserReport.created_at))
            .filter(UserReport.reported_user_id.isnot(None), UserReport.status == "open")
            .group_by(UserReport.reported_user_id).order_by(func.count(UserReport.id).desc()).limit(50).all())
    ids = [r[0] for r in rows]
    users_by = {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    out = []
    for uid, n, last in rows:
        u = users_by.get(uid)
        if not u:
            continue
        code = (u.profile.country if u.profile else "") or ""
        out.append({"id": uid, "username": u.username, "reports": n, "last_report": iso(last),
                    "is_banned": bool(u.is_banned), "country": code, "country_name": _cname(code)})
    return out


@router.get("/actions")
def admin_actions(db: Session = Depends(get_db), ctx: AdminContext = Depends(require_perm("audit.read"))):
    """What administrators did recently (for accountability)."""
    rows = db.query(AdminAction).order_by(AdminAction.created_at.desc()).limit(50).all()
    ids = {x for r in rows for x in (r.admin_id, r.target_id) if x}
    names = {u.id: u.username for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    return [{"action": r.action, "admin": names.get(r.admin_id, "?"), "target": names.get(r.target_id, r.target_id),
             "details": r.details, "at": iso(r.created_at)} for r in rows]
