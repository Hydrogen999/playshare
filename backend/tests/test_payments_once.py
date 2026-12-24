"""Each kind of purchase, against a fake Flutterwave: delivered once even if checked twice."""
import asyncio

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.config import settings
from app.database import Base
from app.models.battlepass import BattlePassPurchase
from app.models.monetize import Gift, GiftLot
from app.models.purchase import Purchase
from app.models.user import User
from app.services import battlepass, flutterwave as flw, ledger, ops


def test_coins_gift_and_battlepass(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(ops, "SessionLocal", lambda: Session(engine))
    monkeypatch.setattr(settings, "FLW_SECRET_KEY", "test")
    paid = {}

    async def fake_get(url, headers, attempts=3):
        ref = url.split("tx_ref=")[1]
        return {"status": "success", "data": {"status": "successful", "tx_ref": ref, "currency": "USD",
                                              "amount": paid[ref] / 100, "id": 1}}

    async def fake_post(url, body, headers, attempts=3):
        return {"status": "success", "data": {"link": "https://pay.test"}}

    monkeypatch.setattr(flw, "_get_with_retry", fake_get)
    monkeypatch.setattr(flw, "_post_with_retry", fake_post)
    grants = []
    real = ledger.grant_tokens
    monkeypatch.setattr(flw, "grant_tokens", lambda *a, **k: (grants.append(a[2]), real(*a, **k)))
    with Session(engine) as db:
        db.add(User(id="u", username="sam", email="s@x.test", password_hash="x"))
        db.add(Gift(id="11111111-1111-1111-1111-111111111111", name="Lion", emoji="L", tier="big", price_cents=1000))
        db.commit()
        for pack in (flw.list_usd_packs()[0]["id"], "gift:11111111-1111-1111-1111-111111111111:1"):
            out = asyncio.run(flw.initialize_transaction(db, "u", "s@x.test", "sam", pack))
            assert out["ok"], out
            row = db.query(Purchase).filter_by(status="pending").one()
            paid[row.reference] = row.amount_kobo
            for _ in range(2):
                assert asyncio.run(flw.verify_transaction(db, row.reference))["ok"]
        assert grants == [500]
        assert [lot.quantity for lot in db.query(GiftLot)] == [1]

        db.add(BattlePassPurchase(user_id="u", season_id="s", reference="psb_t", amount_kobo=200, currency="USD"))
        db.commit()

        class Fake:
            def __init__(self, **k): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass
            async def get(self, *a, **k):
                body = {"status": "success", "data": {"status": "successful", "tx_ref": "psb_t", "currency": "USD", "amount": 2}}
                return type("R", (), {"json": lambda s: body})()

        monkeypatch.setattr(battlepass.httpx, "AsyncClient", Fake)
        assert asyncio.run(battlepass.verify_purchase(db, "psb_t"))["ok"]
        assert asyncio.run(battlepass.verify_purchase(db, "psb_t"))["already_paid"]
