import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.config import settings
from app.database import Base
from app.models.monetize import EarningsEntry, Withdrawal
from app.services import monetize, ops, payouts


@pytest.mark.parametrize("end,status", [("SUCCESSFUL", "paid"), ("FAILED", "rejected"), (None, "pending")])
def test_payout(monkeypatch, end, status):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "FLW_SECRET_KEY", "test")
    monkeypatch.setattr(ops, "get", lambda *a: {"auto_payout_max_cents": 5000})
    sent = []

    def fake(method, path, **kw):
        if path == "/banks/NG":
            return {"data": [{"code": "058", "name": "GTBank Plc"}]}
        if path == "/accounts/resolve":
            return {"data": {"account_name": "OKAFOR ADA"}}
        if path == "/transfers/rates":
            return {"data": {"source": {"amount": 80}}}          # 80 USD buys 100,000 NGN
        if path == "/transfers":
            sent.append(kw["json"]["amount"])
            if end is None:
                raise TimeoutError
            return {"status": "success", "data": {"id": 7}}
        return {"data": {"status": end}}

    monkeypatch.setattr(payouts, "_call", fake)
    with Session(engine) as db:
        db.add(Withdrawal(id="w", user_id="u", amount_cents=1000, bank_name="GTBank", account_name="Ada Okafor", account_number="0123456789"))
        db.commit()
        payouts.auto(db, "u")
        payouts.auto(db, "u")
        assert sent == [12500]                                   # $10, sent once
        if end is None:                                          # unclear: admin cannot pay twice by accident
            with pytest.raises(monetize.MoneyError):
                monetize.decide(db, type("A", (), {"id": "admin"})(), "w", "paid", "bank app")
        payouts.sync(db)
        assert db.get(Withdrawal, "w").status == status
        assert db.query(EarningsEntry).filter_by(kind="reversal").count() == (end == "FAILED")
