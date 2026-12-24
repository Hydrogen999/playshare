"""Admin: the gift catalog, creator withdrawals and the money overview."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.admin_log import AdminAction
from app.models.monetize import Gift
from app.services import monetize as svc
from app.services.admin_deps import AdminContext, require_perm

router = APIRouter(prefix="/api/v1/admin/money", tags=["admin-money"])


def _log(db: Session, ctx: AdminContext, action: str, target: str | None, details: str) -> None:
    db.add(AdminAction(admin_id=ctx.user.id, action=action[:24], target_id=target, details=details[:255]))


class GiftIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    emoji: str = Field(..., min_length=1, max_length=16)
    price_cents: int = Field(..., ge=1, le=10_000_000)
    tier: str = "small"
    active: bool = True
    sort: int = Field(0, ge=0, le=9999)


def _check(d: GiftIn) -> None:
    if d.tier not in ("small", "big", "epic"):
        raise HTTPException(422, "The animation size must be small, big or epic.")


@router.get("/overview")
def overview(ctx: AdminContext = Depends(require_perm("payouts.read")), db: Session = Depends(get_db)):
    return svc.overview(db)


@router.get("/coin-alerts")
def coin_alerts(ctx: AdminContext = Depends(require_perm("payouts.read")), db: Session = Depends(get_db)):
    from app.models.coin_alert import CoinAlert
    from app.models.user import User
    rows = db.query(CoinAlert, User.username).outerjoin(User, User.id == CoinAlert.user_id).order_by(CoinAlert.id.desc()).limit(100)
    return [{"user_id": a.user_id, "username": n, "coins": a.amount, "reason": a.reason, "at": a.created_at.isoformat()} for a, n in rows]


@router.get("/records/{username}")
def records(username: str, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    """One account's records, for a lawful police or court request. Needs a recent 2FA code."""
    ctx.require_fresh()
    from app.models.access_event import AccessEvent
    from app.models.monetize import PayoutAccount, Withdrawal
    from app.models.purchase import Purchase
    from app.models.safety import UserReport
    from app.models.user import User
    u = db.query(User).filter(User.username == username.lstrip("@")).first()
    if not u:
        raise HTTPException(404, "No such user.")
    def rows(model, column):
        return [{c.name: str(getattr(r, c.name)) for c in model.__table__.columns}
                for r in db.query(model).filter(column == u.id).all()]
    print(f"[records] admin {ctx.user.id} exported records of {u.id}")
    return {"account": {"id": u.id, "username": u.username, "email": u.email, "created_at": str(u.created_at),
                        "profile_country": u.profile.country if u.profile else ""},
            "connections": rows(AccessEvent, AccessEvent.user_id), "purchases": rows(Purchase, Purchase.user_id),
            "payout_account": rows(PayoutAccount, PayoutAccount.user_id), "withdrawals": rows(Withdrawal, Withdrawal.user_id),
            "reports_against": rows(UserReport, UserReport.reported_user_id)}


@router.get("/identities")
def identities(ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    from app.models.identity import Identity
    from app.models.user import User
    rows = db.query(Identity, User).join(User, User.id == Identity.user_id).order_by(Identity.created_at.desc()).limit(500)
    return [{"username": u.username, "email": u.email, "name": i.real_name, "phone": i.phone,
             "phone_country": i.phone_country, "ip_country": i.ip_country,
             "match": bool(i.phone_country) and i.phone_country == i.ip_country} for i, u in rows]


@router.get("/relay-reports")
def relay_reports(ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    from app.models.relay import RelayClip, RelayReport
    from app.models.user import User
    rows = (db.query(RelayClip, User.username, func.count(RelayReport.user_id)).join(RelayReport, RelayReport.part_id == RelayClip.id)
            .join(User, User.id == RelayClip.user_id).group_by(RelayClip.id, User.username).limit(200).all())
    return [{"id": c.id, "username": n, "url": c.media_url, "reports": k} for c, n, k in rows]


@router.post("/relay-reports/{part_id}/{action}")
def review_relay(part_id: str, action: str, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    from app.models.relay import RelayClip, RelayReport
    db.query(RelayReport).filter(RelayReport.part_id == part_id).delete()
    if action == "delete":
        db.query(RelayClip).filter(RelayClip.id == part_id).delete()
    db.commit()
    return {"ok": True}


@router.get("/gifts")
def gifts(ctx: AdminContext = Depends(require_perm("settings.read")), db: Session = Depends(get_db)):
    return svc.catalog(db, include_inactive=True)


@router.post("/gifts")
def add_gift(d: GiftIn, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    _check(d)
    g = Gift(name=d.name.strip(), emoji=d.emoji.strip(), price_cents=d.price_cents, tier=d.tier, active=d.active, sort=d.sort)
    db.add(g)
    db.flush()
    _log(db, ctx, "gift_add", g.id, f"{g.name} ${g.price_cents / 100:.2f}")
    db.commit()
    return {"id": g.id}


@router.put("/gifts/{gift_id}")
def edit_gift(gift_id: str, d: GiftIn, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    _check(d)
    g = db.get(Gift, gift_id)
    if g is None:
        raise HTTPException(404, "That gift does not exist.")
    before = g.price_cents
    g.name, g.emoji, g.price_cents, g.tier, g.active, g.sort = d.name.strip(), d.emoji.strip(), d.price_cents, d.tier, d.active, d.sort
    _log(db, ctx, "gift_edit", g.id, f"{g.name} ${before / 100:.2f} -> ${g.price_cents / 100:.2f}, active={g.active}")
    db.commit()
    return {"ok": True}


@router.get("/withdrawals")
def withdrawals(status: str = "pending", ctx: AdminContext = Depends(require_perm("payouts.read")), db: Session = Depends(get_db)):
    if status not in ("pending", "approved", "paid", "rejected", "all"):
        raise HTTPException(400, "Unknown list.")
    return svc.withdrawals_for_admin(db, status)


class DecideIn(BaseModel):
    action: str
    reference: str = ""


@router.post("/withdrawals/{wid}")
def decide(wid: str, d: DecideIn, ctx: AdminContext = Depends(require_perm("payouts.manage")), db: Session = Depends(get_db)):
    if d.action not in ("approve", "paid", "reject"):
        raise HTTPException(400, "Unknown action.")
    ctx.require_fresh()                      # moving money needs a recent 2FA code
    try:
        out = svc.decide(db, ctx.user, wid, d.action, d.reference)
    except svc.MoneyError as e:
        raise HTTPException(e.status_code, e.message)
    _log(db, ctx, "payout_" + d.action[:10], wid, f"{d.action} {d.reference}"[:200])
    db.commit()
    return out
