"""Admin: the gift catalog, creator withdrawals and the money overview."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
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


def _tell(ids, title, body):
    import threading
    from app.services.push import send_push
    threading.Thread(target=send_push, args=(ids, title, body, {"type": "announcement"}, "announcement"), daemon=True).start()


@router.get("/battles")
def battles(ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    from app.models.battle import BattleEntry, CountryBattle
    from app.models.user import User
    out = []
    for b in db.query(CountryBattle).filter(CountryBattle.winner_id == "").all():
        rows = db.query(BattleEntry, User.username).join(User, User.id == BattleEntry.user_id).filter(BattleEntry.battle_id == b.id)
        rows = rows.all()
        from app.services.battle_results import results
        out.append({"id": b.id, "title": b.title, "game": b.game,
                    "results": results(db, b, {e.user_id: n for e, n in rows}), "countries": f"{b.country_a} v {b.country_b}", "coins": b.coins,
                    "players": [{"id": e.user_id, "name": n, "country": e.country, "picked": e.picked} for e, n in rows]})
    return out


@router.post("/battles")
def create_battle(data: dict, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    ctx.require_fresh()
    from app.models.battle import CountryBattle
    from app.models.monetize import Gift
    from app.models.user import User
    from app.services.access import countries
    a, b = str(data.get("a", "")).upper().strip(), str(data.get("b", "")).upper().strip()
    coins, gift = str(data.get("coins", "")), str(data.get("gift", "")).strip()
    g = db.query(Gift).filter(Gift.name.ilike(gift)).first() if gift else None
    if len(a) != 2 or len(b) != 2 or a == b or not coins.isdigit() or not 0 < int(coins) <= 100_000 or (gift and not g):
        raise HTTPException(400, "Use two country codes (NG, US), 1 to 100000 coins and an existing gift name or none.")
    title, game = str(data.get("title", ""))[:80] or f"{a} v {b}", str(data.get("game", ""))[:30] or "chess"
    db.add(CountryBattle(title=title, game=game, country_a=a, country_b=b, coins=int(coins), gift_id=g.id if g else ""))
    db.commit()
    ids = [i for (i,) in db.query(User.id).all()]
    _tell([i for i, c in countries(db, ids).items() if c in (a, b)], title, f"{game}: register now and win {coins} coins")
    return {"ok": True}


@router.post("/battles/{battle_id}/{action}/{user_id}")
def battle_player(battle_id: str, action: str, user_id: str, ctx: AdminContext = Depends(require_perm("settings.write")),
                  db: Session = Depends(get_db)):
    ctx.require_fresh()
    from app.models.battle import BattleEntry, CountryBattle
    from app.models.monetize import Gift, GiftLot
    from app.services.ledger import grant_tokens
    b = db.query(CountryBattle).filter(CountryBattle.id == battle_id).with_for_update().first()
    e = db.get(BattleEntry, (battle_id, user_id))
    if not b or not e or b.winner_id:
        raise HTTPException(409, "Not possible: the prize may already be paid.")
    if action == "pick":
        e.picked = True
        from datetime import datetime, timezone
        from app.models.battle import BattlePick
        if not db.get(BattlePick, (battle_id, user_id)):
            db.add(BattlePick(battle_id=battle_id, user_id=user_id, at=datetime.now(timezone.utc)))
        db.commit()
        _tell([user_id], b.title, "You were picked to play!")
    elif action == "winner" and e.picked:
        b.winner_id = user_id
        grant_tokens(db, user_id, b.coins, reason="country_battle", idempotency_key=f"battle:{b.id}")
        g = db.get(Gift, b.gift_id) if b.gift_id else None
        if g:
            lot = db.query(GiftLot).filter_by(user_id=user_id, gift_id=g.id, unit_cents=0).first()
            if not lot:
                lot = GiftLot(user_id=user_id, gift_id=g.id, unit_cents=0, quantity=0)
                db.add(lot)
            lot.quantity += 1
        db.commit()
        _tell([user_id], b.title, f"You won {b.coins} coins!")
    else:
        raise HTTPException(400, "Pick the player before naming them the winner.")
    return {"ok": True}


@router.get("/support")
def support_inbox(ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    from app.models.support import SupportMessage
    rows = db.query(SupportMessage).filter(SupportMessage.done.is_(False)).order_by(SupportMessage.id).limit(200).all()
    return [{"id": r.id, "email": r.email, "topic": r.topic, "message": r.message} for r in rows]


@router.post("/support/{message_id}/done")
def support_done(message_id: int, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    from app.models.support import SupportMessage
    db.query(SupportMessage).filter(SupportMessage.id == message_id).update({"done": True})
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
