import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.config import settings
from app.database import Base
from app.models.monetize import Withdrawal
from app.models.user import User
from app.routers import payout_options as po
from app.services import ops, payouts


def test_picker_then_ghana_payout(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "FLW_SECRET_KEY", "test")
    rules = {"payout_rules": "GH:2000:100", "auto_payout_max_cents": 5000}
    monkeypatch.setattr(ops, "get", lambda *a: rules)
    sent = []

    def fake(method, path, **kw):
        if path == "/banks/GH":
            return {"status": "success", "data": [{"id": 1, "code": "GH01", "name": "GCB Bank"}]}
        if path == "/transfers/rates":
            return {"data": {"source": {"amount": 8000}}}        # 8,000 USD buys 100,000 GHS
        sent.append(kw["json"])
        return {"status": "success", "data": {"id": 1}}

    monkeypatch.setattr(payouts, "_call", fake)
    with Session(engine) as db:
        db.add(User(id="u", username="u", email="u@x.test", password_hash="x"))
        db.commit()
        me = db.get(User, "u")
        form = {"country": "GH", "bank_code": "GH01", "branch_code": "GH010101", "account_number": "0123456789", "account_name": "Ama Mensah"}
        with pytest.raises(HTTPException):
            po.save({**form, "country": "US"}, me, db)
        po.save(form, me, db)
        db.add(Withdrawal(id="w", user_id="u", amount_cents=2100, bank_name="GCB Bank", account_name="Ama Mensah", account_number="0123456789"))
        db.commit()
        payouts.auto(db, "u")
        assert (sent[0]["amount"], sent[0]["currency"], sent[0]["destination_branch_code"]) == (250, "GHS", "GH010101")
