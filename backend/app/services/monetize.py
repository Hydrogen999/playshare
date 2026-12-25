"""The gift shop, owned gifts, creator earnings and withdrawals. The server decides every amount."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.monetize import EarningsEntry, Gift, GiftLot, GiftSend, LiveStream, PayoutAccount, Withdrawal
from app.models.user import User
from app.services import money_rules as rules
from app.services import ops
from app.services.ledger import LedgerError, TREASURY_ACCOUNT, get_balance, post_transaction


class MoneyError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


def _now() -> datetime:
    return datetime.now(timezone.utc)


DEFAULT_GIFTS = [  # (name, emoji, price in cents, tier)
    ("Rose", "🌹", 10, "small"), ("Heart", "❤️", 50, "small"), ("Bird", "🐦", 150, "small"), ("Cake", "🎂", 500, "small"),
    ("Sports car", "🏎️", 2000, "big"), ("Lion", "🦁", 7000, "big"), ("Rocket", "🚀", 20000, "epic"), ("Castle", "🏰", 50000, "epic"),
]


def seed_defaults(db: Session) -> None:
    if db.query(Gift).count() == 0:
        for i, (n, e, c, t) in enumerate(DEFAULT_GIFTS):
            db.add(Gift(name=n, emoji=e, price_cents=c, tier=t, sort=i))
        db.commit()


def gift_view(g: Gift, m: dict) -> dict:
    return {"id": g.id, "name": g.name, "emoji": g.emoji, "tier": g.tier, "price_cents": g.price_cents, "active": g.active,
            "sort": g.sort, "cash_only": g.price_cents > m["coin_max_cents"], "coins": rules.coins_for_cents(g.price_cents, m["coin_value_micro"])}


def catalog(db: Session, include_inactive: bool = False) -> list[dict]:
    seed_defaults(db)
    m = ops.get("money", db)
    q = db.query(Gift)
    if not include_inactive:
        q = q.filter(Gift.active.is_(True))
    return [gift_view(g, m) for g in q.order_by(Gift.sort, Gift.price_cents).all()]


def inventory(db: Session, user: User) -> list[dict]:
    rows = db.query(GiftLot).filter(GiftLot.user_id == user.id, GiftLot.quantity > 0).all()
    gifts = {g.id: g for g in db.query(Gift).filter(Gift.id.in_({r.gift_id for r in rows})).all()} if rows else {}
    out: dict[str, dict] = {}
    for r in rows:
        g = gifts.get(r.gift_id)
        if g is None:
            continue
        o = out.setdefault(g.id, {"gift_id": g.id, "name": g.name, "emoji": g.emoji, "tier": g.tier, "quantity": 0})
        o["quantity"] += r.quantity
    return sorted(out.values(), key=lambda x: x["name"])


def buy(db: Session, user: User, gift_id: str, qty) -> dict:
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        qty = 1
    if not 1 <= qty <= rules.MAX_GIFT_QTY:
        raise MoneyError(422, f"You can buy 1 to {rules.MAX_GIFT_QTY} at a time.")
    g = db.get(Gift, gift_id)
    if g is None or not g.active:
        raise MoneyError(404, "This gift is not in the shop.")
    m = ops.get("money", db)
    if g.price_cents > m["coin_max_cents"]:
        raise MoneyError(403, "This gift can only be bought with real money.")
    coins = rules.coins_for_cents(g.price_cents, m["coin_value_micro"]) * qty
    try:
        post_transaction(db, "gift_buy", [(user.id, -coins), (TREASURY_ACCOUNT, coins)], notes=f"{qty} x {g.name}", created_by=user.id)
    except LedgerError:
        raise MoneyError(402, "You do not have enough coins. Buy more coins first.")
    lot = db.query(GiftLot).filter(GiftLot.user_id == user.id, GiftLot.gift_id == g.id, GiftLot.unit_cents == g.price_cents).with_for_update().first()
    if lot is None:
        lot = GiftLot(user_id=user.id, gift_id=g.id, unit_cents=g.price_cents, quantity=0)
        db.add(lot)
    lot.quantity += qty
    db.commit()
    return {"coins_spent": coins, "balance": get_balance(db, user.id), "inventory": inventory(db, user)}


def send(db: Session, me: User, stream: LiveStream, gift_id: str, qty, now: datetime | None = None, receiver_id: str | None = None) -> dict:
    """Use gifts you own on a live stream. The commission is taken here, at the moment of gifting."""
    from app.services.restrict import frozen
    if frozen(me, db):
        raise MoneyError(403, "Gifting on this account is paused. Contact support.")
    now = now or _now()
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        qty = 1
    if not 1 <= qty <= rules.MAX_GIFT_QTY:
        raise MoneyError(422, f"You can send 1 to {rules.MAX_GIFT_QTY} at a time.")
    if stream.ended_at is not None:
        raise MoneyError(410, "This live has ended.")
    from app.services.stage import on_stage
    receiver = receiver_id or stream.host_id
    if not on_stage(stream, receiver):
        raise MoneyError(409, "That person is no longer on the live.")
    if receiver == me.id:
        raise MoneyError(400, "You cannot send a gift to yourself.")
    g = db.get(Gift, gift_id)
    if g is None:
        raise MoneyError(404, "This gift does not exist.")
    lots = (db.query(GiftLot).filter(GiftLot.user_id == me.id, GiftLot.gift_id == gift_id, GiftLot.quantity > 0)
            .order_by(GiftLot.unit_cents.asc()).with_for_update().all())
    if sum(x.quantity for x in lots) < qty:
        raise MoneyError(409, "You do not own enough of this gift. Buy it in the gift shop first.")
    need, value = qty, 0
    for lot in lots:
        take = min(lot.quantity, need)
        lot.quantity -= take
        value += take * lot.unit_cents
        need -= take
        if need == 0:
            break
    m = ops.get("money", db)
    pct = m["commission_pct"]
    creator, platform = rules.split(value, pct)
    send_row = GiftSend(sender_id=me.id, receiver_id=receiver, stream_id=stream.id, gift_id=g.id, gift_name=g.name, emoji=g.emoji,
                        quantity=qty, value_cents=value, commission_pct=pct, creator_cents=creator, platform_cents=platform, created_at=now)
    db.add(send_row)
    db.flush()
    db.add(EarningsEntry(user_id=receiver, kind="gift", amount_cents=creator, available_at=rules.available_at(now, m["hold_days"]),
                         ref_id=send_row.id, note=f"{qty} x {g.name} on live"))
    stream.gifts_cents += value
    stream.creator_cents += creator
    db.commit()
    return {"sender_id": me.id, "sender_username": me.username, "receiver_id": receiver, "gift_id": g.id, "name": g.name, "emoji": g.emoji, "tier": g.tier,
            "quantity": qty, "value_cents": value, "stream_total_cents": stream.gifts_cents}


# ------------------------------------------------------------------ earnings
def _entries(db: Session, user_id: str):
    return [(e.amount_cents, e.available_at) for e in db.query(EarningsEntry).filter(EarningsEntry.user_id == user_id).all()]


def account_view(db: Session, user_id: str) -> dict | None:
    a = db.get(PayoutAccount, user_id)
    if a is None:
        return None
    return {"bank_name": a.bank_name, "account_name": a.account_name, "account_number_masked": rules.mask(a.account_number)}


def summary(db: Session, user: User, now: datetime | None = None) -> dict:
    now = now or _now()
    m = ops.get("money", db)
    avail, pend = rules.balances(_entries(db, user.id), now)
    gross = db.query(func.coalesce(func.sum(GiftSend.value_cents), 0)).filter(GiftSend.receiver_id == user.id).scalar()
    hist = db.query(Withdrawal).filter(Withdrawal.user_id == user.id).order_by(Withdrawal.created_at.desc()).limit(20).all()
    return {"available_cents": avail, "pending_cents": pend, "lifetime_gifts_cents": int(gross or 0),
            "creator_share_pct": 100 - m["commission_pct"], "min_withdraw_cents": m["min_withdraw_cents"], "hold_days": m["hold_days"],
            "account": account_view(db, user.id),
            "withdrawals": [{"id": w.id, "amount_cents": w.amount_cents, "status": w.status, "reference": w.reference if w.status == "rejected" else None,
                             "created_at": rules.aware(w.created_at).isoformat()} for w in hist]}


def set_account(db: Session, user: User, bank_name, account_name, account_number) -> dict:
    try:
        c = rules.clean_account(bank_name, account_name, account_number)
    except ValueError as e:
        raise MoneyError(422, str(e))
    a = db.get(PayoutAccount, user.id)
    if a is None:
        a = PayoutAccount(user_id=user.id, **c)
        db.add(a)
    else:
        a.bank_name, a.account_name, a.account_number, a.updated_at = c["bank_name"], c["account_name"], c["account_number"], _now()
    db.commit()
    return account_view(db, user.id)


def withdraw(db: Session, user: User, amount_cents, now: datetime | None = None) -> dict:
    from app.services.restrict import frozen
    if frozen(user, db):
        raise MoneyError(403, "Withdrawals on this account are paused. Contact support.")
    cap = ops.get("restrictions", db)["max_withdraw_cents"]
    if str(amount_cents).isdigit() and int(amount_cents) > cap:
        raise MoneyError(400, f"The largest withdrawal is ${cap / 100:,.2f}.")
    now = now or _now()
    m = ops.get("money", db)
    a = db.get(PayoutAccount, user.id)
    from app.models.payout_route import PayoutRoute
    route = db.get(PayoutRoute, user.id)
    if a is not None and route and route.account_number == a.account_number and str(amount_cents).isdigit():
        from app.services.payouts import country_rules
        rule = country_rules(db).get(route.country)
        if not rule:
            raise MoneyError(403, "Withdrawals are not available in your country yet.")
        if int(amount_cents) < rule[0] or int(amount_cents) <= rule[1]:
            raise MoneyError(400, f"The minimum withdrawal in your country is ${max(rule[0], rule[1] + 1) / 100:,.2f}.")
    if a is not None:
        from app.services.identity import payout_problem
        problem = payout_problem(db, user.id, a.account_name)
        if problem:
            raise MoneyError(403, problem)
    if a is None:
        raise MoneyError(409, "Add your bank account first.")
    try:
        amount = int(amount_cents)
    except (TypeError, ValueError):
        raise MoneyError(422, "Enter an amount.")
    if amount < m["min_withdraw_cents"]:
        raise MoneyError(422, f"The smallest withdrawal is ${m['min_withdraw_cents'] / 100:.2f}.")
    # lock this person's book so two taps cannot both pass the balance check
    db.query(EarningsEntry).filter(EarningsEntry.user_id == user.id).with_for_update().all()
    if db.query(Withdrawal).filter(Withdrawal.user_id == user.id, Withdrawal.status.in_(("pending", "approved"))).count():
        raise MoneyError(409, "You already have a withdrawal waiting. Wait until it is paid.")
    avail, _pend = rules.balances(_entries(db, user.id), now)
    if amount > avail:
        raise MoneyError(409, f"You can withdraw up to ${max(avail, 0) / 100:.2f} right now. New earnings unlock after {m['hold_days']} days.")
    w = Withdrawal(user_id=user.id, amount_cents=amount, bank_name=a.bank_name, account_name=a.account_name, account_number=a.account_number, created_at=now)
    db.add(w)
    db.flush()
    db.add(EarningsEntry(user_id=user.id, kind="withdrawal", amount_cents=-amount, available_at=now, ref_id=w.id, note="Withdrawal request"))
    db.commit()
    return summary(db, user, now)


# ------------------------------------------------------------------ admin side
def withdrawals_for_admin(db: Session, status: str) -> list[dict]:
    q = db.query(Withdrawal)
    if status != "all":
        q = q.filter(Withdrawal.status == status)
    rows = q.order_by(Withdrawal.created_at.asc() if status == "pending" else Withdrawal.created_at.desc()).limit(200).all()
    names = {u.id: u.username for u in db.query(User).filter(User.id.in_({r.user_id for r in rows})).all()} if rows else {}
    return [{"id": w.id, "user_id": w.user_id, "username": names.get(w.user_id, "?"), "amount_cents": w.amount_cents, "status": w.status,
             "bank_name": w.bank_name, "account_name": w.account_name, "account_number": w.account_number, "reference": w.reference,
             "created_at": rules.aware(w.created_at).isoformat(), "decided_at": rules.aware(w.decided_at).isoformat() if w.decided_at else None}
            for w in rows]


def decide(db: Session, admin: User, wid: str, action: str, reference: str = "", now: datetime | None = None) -> dict:
    now = now or _now()
    w = db.query(Withdrawal).filter(Withdrawal.id == wid).with_for_update().first()
    if w is None:
        raise MoneyError(404, "That withdrawal does not exist.")
    ref = (reference or "").strip()[:120]
    from app.models.payout_transfer import PayoutTransfer
    t = db.get(PayoutTransfer, wid)
    if t and t.status != "done" and admin.id != "auto" and action != "approve" and not ref.startswith("CHECKED"):
        raise MoneyError(409, "An automatic transfer is in progress. Check Flutterwave first, then start your note with CHECKED.")
    if action == "approve" and w.status == "pending":
        w.status = "approved"
    elif action == "paid" and w.status in ("pending", "approved"):
        w.status = "paid"
        w.reference = ref or None
    elif action == "reject" and w.status in ("pending", "approved"):
        if not ref:
            raise MoneyError(422, "Write the reason, the creator will see it.")
        w.status, w.reference = "rejected", ref
        db.add(EarningsEntry(user_id=w.user_id, kind="reversal", amount_cents=w.amount_cents, available_at=now, ref_id=w.id, note="Withdrawal rejected"))
    else:
        raise MoneyError(409, f"This withdrawal is already {w.status}.")
    w.decided_at, w.decided_by = now, admin.id
    db.commit()
    return {"id": w.id, "status": w.status}


def overview(db: Session, now: datetime | None = None) -> dict:
    now = now or _now()
    sums = db.query(func.coalesce(func.sum(GiftSend.value_cents), 0), func.coalesce(func.sum(GiftSend.creator_cents), 0),
                    func.coalesce(func.sum(GiftSend.platform_cents), 0)).one()
    owed = sum(rules.balances(_entries(db, uid), now)[0] + rules.balances(_entries(db, uid), now)[1]
               for (uid,) in db.query(EarningsEntry.user_id).distinct().all())
    pending = db.query(func.coalesce(func.sum(Withdrawal.amount_cents), 0)).filter(Withdrawal.status.in_(("pending", "approved"))).scalar()
    return {"gifts_value_cents": int(sums[0]), "creators_cents": int(sums[1]), "zuno_cents": int(sums[2]),
            "owed_to_creators_cents": int(owed), "withdrawals_waiting_cents": int(pending or 0)}
