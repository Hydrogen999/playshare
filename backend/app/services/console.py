"""Numbers and actions for the admin console."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.console import AdminAudit
from app.models.money import RevenueEvent
from app.models.premium import PremiumSubscription
from app.models.promo import AdCampaign
from app.models.safety import UserReport
from app.models.user import Profile, User
from app.models.verification import VerificationApplication


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sum(db: Session, since: datetime | None = None, kind: str | None = None) -> int:
    q = db.query(func.coalesce(func.sum(RevenueEvent.amount_cents), 0))
    if since:
        q = q.filter(RevenueEvent.created_at >= since)
    if kind:
        q = q.filter(RevenueEvent.kind == kind)
    return int(q.scalar() or 0)


def overview(db: Session) -> dict:
    now = _now()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month0 = day0.replace(day=1)
    total = db.query(User).count()
    banned = db.query(User).filter(User.is_banned.is_(True)).count()

    def active(delta):
        return (db.query(Profile).join(User, User.id == Profile.user_id)
                .filter(Profile.last_seen >= now - delta, User.is_banned.is_(False)).count())

    a24, a7, a30 = active(timedelta(hours=24)), active(timedelta(days=7)), active(timedelta(days=30))
    premium = (db.query(func.count(func.distinct(PremiumSubscription.user_id)))
               .filter(PremiumSubscription.status == "active", PremiumSubscription.expires_at > now).scalar() or 0)
    live_users = max(total - banned, 0)

    series = {}
    for e in db.query(RevenueEvent).filter(RevenueEvent.created_at >= now - timedelta(days=30)).all():
        d = (e.created_at if e.created_at.tzinfo else e.created_at.replace(tzinfo=timezone.utc)).date().isoformat()
        series[d] = series.get(d, 0) + e.amount_cents
    days = [(now - timedelta(days=i)).date().isoformat() for i in range(29, -1, -1)]

    return {
        "users": {
            "total": total, "banned": banned, "active_24h": a24, "active_7d": a7, "active_30d": a30,
            "inactive": max(live_users - a30, 0), "premium": int(premium), "free": max(live_users - int(premium), 0),
            "verified": db.query(VerificationApplication).filter(VerificationApplication.status == "approved").count(),
            "new_today": db.query(User).filter(User.created_at >= day0).count(),
            "new_7d": db.query(User).filter(User.created_at >= now - timedelta(days=7)).count(),
            "new_30d": db.query(User).filter(User.created_at >= now - timedelta(days=30)).count(),
        },
        "revenue_cents": {
            "today": _sum(db, day0), "last_7d": _sum(db, now - timedelta(days=7)), "this_month": _sum(db, month0),
            "all_time": _sum(db),
            "month_by_source": {k: _sum(db, month0, k) for k in ("premium", "ads", "verification", "refund")},
        },
        "revenue_series": [{"date": d, "cents": series.get(d, 0)} for d in days],
        "queues": {
            "ads_pending": db.query(AdCampaign).filter(AdCampaign.status == "pending_review").count(),
            "verification_pending": db.query(VerificationApplication).filter(VerificationApplication.status == "under_review").count(),
            "reports_open": db.query(UserReport).filter(UserReport.status == "open").count(),
            "refunds_due": db.query(AdCampaign).filter(AdCampaign.refund_state == "due").count(),
        },
        "ads": {
            "live": db.query(AdCampaign).filter(AdCampaign.status == "live", AdCampaign.paused.is_(False)).count(),
            "impressions": int(db.query(func.coalesce(func.sum(AdCampaign.impressions), 0)).scalar() or 0),
            "clicks": int(db.query(func.coalesce(func.sum(AdCampaign.clicks), 0)).scalar() or 0),
        },
    }


def users(db: Session, q: str, flt: str, page: int) -> dict:
    now = _now()
    query = db.query(User, Profile).outerjoin(Profile, Profile.user_id == User.id)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(User.username.ilike(like), User.email.ilike(like)))
    if flt == "banned":
        query = query.filter(User.is_banned.is_(True))
    elif flt == "active":
        query = query.filter(Profile.last_seen >= now - timedelta(days=7), User.is_banned.is_(False))
    elif flt == "inactive":
        query = query.filter(User.is_banned.is_(False), or_(Profile.last_seen.is_(None), Profile.last_seen < now - timedelta(days=30)))
    elif flt == "premium":
        ids = db.query(PremiumSubscription.user_id).filter(PremiumSubscription.status == "active", PremiumSubscription.expires_at > now)
        query = query.filter(User.id.in_(ids))
    total = query.count()
    rows = query.order_by(User.created_at.desc()).offset(max(page, 0) * 50).limit(50).all()
    prem = {r[0] for r in db.query(PremiumSubscription.user_id).filter(
        PremiumSubscription.status == "active", PremiumSubscription.expires_at > now,
        PremiumSubscription.user_id.in_([u.id for u, _ in rows] or [""])).all()}
    ver = {r[0] for r in db.query(VerificationApplication.user_id).filter(
        VerificationApplication.status == "approved", VerificationApplication.user_id.in_([u.id for u, _ in rows] or [""])).all()}
    return {"total": total, "page": page, "users": [{
        "id": u.id, "username": u.username, "email": u.email, "banned": u.is_banned, "premium": u.id in prem,
        "verified": u.id in ver, "country": p.country if p else "",
        "last_seen": p.last_seen.isoformat() if p and p.last_seen else None,
        "created_at": u.created_at.isoformat() if u.created_at else None} for u, p in rows]}


def audit(db: Session, admin_email: str, action: str, target: str = "", meta: dict | None = None, ip: str = "") -> None:
    db.add(AdminAudit(admin_email=admin_email, action=action, target=target[:80], meta=meta or {}, ip=ip[:64]))
    db.commit()


def audit_list(db: Session, limit: int = 100) -> list[dict]:
    return [{"admin": a.admin_email, "action": a.action, "target": a.target, "meta": a.meta, "ip": a.ip,
             "at": a.created_at.isoformat()} for a in db.query(AdminAudit).order_by(AdminAudit.created_at.desc()).limit(limit).all()]
