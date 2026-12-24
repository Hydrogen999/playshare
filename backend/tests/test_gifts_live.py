"""Gift shop, live streams, creator earnings and withdrawals. Run from backend/:   pytest tests/test_gifts_live.py -q
In-memory SQLite, no network."""
import os
import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./_pytest_unused.db")
os.environ.setdefault("SECRET_KEY", "dev-secret-test")

from fastapi import Depends, FastAPI, Header                   # noqa: E402
from fastapi.testclient import TestClient                      # noqa: E402
from sqlalchemy import create_engine                           # noqa: E402
from sqlalchemy.orm import sessionmaker                        # noqa: E402
from sqlalchemy.pool import StaticPool                         # noqa: E402

from app import models                                         # noqa: F401,E402
from app.config import settings                                # noqa: E402
from app.database import Base, get_db                          # noqa: E402
from app.deps import get_current_user                          # noqa: E402
from app.models.monetize import EarningsEntry, GiftSend, LiveStream, Withdrawal   # noqa: E402
from app.models.reels import UserFollow                        # noqa: E402
from app.models.safety import UserBlock                        # noqa: E402
from app.models.user import User                               # noqa: E402
from app.models.verification import VerificationApplication    # noqa: E402
from app.routers import earnings, gifts, streams               # noqa: E402
from app.services import flutterwave, ops, ratelimit           # noqa: E402
from app.services import money_rules as rules                  # noqa: E402
from app.services import monetize as svc                       # noqa: E402
from app.services import streams as stream_svc                 # noqa: E402
from app.services.ledger import bootstrap_ledger, get_balance, grant_tokens   # noqa: E402


# ---------------------------------------------------------------- rules
def test_rules_money_math():
    assert rules.coins_for_cents(7000, 5000) == 14000 and rules.coins_for_cents(10, 5000) == 20 and rules.coins_for_cents(1, 5000) == 2
    assert rules.split(50000, 30) == (35000, 15000)                    # a $500 gift, 30% commission: creator gets $350
    c, p = rules.split(999, 40)
    assert c + p == 999 and c == 599
    assert rules.split(100, 0) == (100, 0)


def test_rules_balances_and_go_live():
    now = datetime.now(timezone.utc)
    ent = [(1000, now - timedelta(days=8)), (500, now + timedelta(days=3)), (-400, now)]
    assert rules.balances(ent, now) == (600, 500)
    m = {"live_require_verified": True, "live_min_followers": 1000}
    assert rules.can_go_live(5000, False, m) == (True, "")
    assert rules.can_go_live(0, True, m) == (True, "")
    assert rules.can_go_live(999, False, m)[0] is False
    assert rules.can_go_live(1000, False, m) == (True, "")


def test_rules_account():
    assert rules.clean_account("GTBank", "Ada Obi", "0123 4567-89")["account_number"] == "0123456789"
    for bad in (("", "A B", "0123456789"), ("GTB", "A", "0123456789"), ("GTB", "Ada", "12ab")):
        with pytest.raises(ValueError):
            rules.clean_account(*bad)
    assert rules.mask("0123456789") == "******6789"


def test_money_settings_validation():
    ok = ops.validate("money", ops.DEFAULTS["money"])
    assert ok["commission_pct"] == 40
    for bad in ({"commission_pct": 95}, {"coin_packs": []}, {"coin_packs": [{"coins": 5, "cents": 10}]},
                {"coin_packs": [{"coins": 5, "cents": 100}, {"coins": 5, "cents": 100}]}):
        with pytest.raises(ValueError):
            ops.validate("money", {**ops.DEFAULTS["money"], **bad})


# ---------------------------------------------------------------- API
@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setattr("app.services.identity.payout_problem", lambda *a: None)   # covered in test_identity.py
    monkeypatch.setitem(ops.DEFAULTS["money"], "coin_max_cents", 1_000_000)   # older tests buy big gifts with coins
    monkeypatch.setitem(ops.DEFAULTS["restrictions"], "max_withdraw_cents", 10_000_000)
    monkeypatch.setattr(settings, "LIVEKIT_URL", "wss://example.livekit.cloud")
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", "APIkey123")
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", "secret-secret-secret-secret-123456")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(ops, "SessionLocal", Session)       # settings read without a session use the test database
    app = FastAPI()
    for r in (gifts.router, streams.router, earnings.router):
        app.include_router(r)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    def current(x_user: str = Header(...), db=Depends(_db)):
        return db.get(User, x_user)

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = current
    ratelimit._hits.clear()
    ops._cache.clear()
    stream_svc._rooms.clear()
    stream_svc._host_seen.clear()
    s = Session()
    users = {}
    for name in ("star", "fan", "newbie", "other"):
        u = User(email=f"{name}@x.io", username=name, password_hash="x")
        s.add(u); s.flush(); users[name] = u.id
    s.add(VerificationApplication(user_id=users["star"], full_name="Star", username="star", category="public_figure", reason="x", status="approved"))
    s.add(UserFollow(follower_id=users["fan"], following_id=users["star"]))
    s.add(UserFollow(follower_id=users["other"], following_id=users["star"]))
    s.commit()
    bootstrap_ledger(s)
    ops.save(s, "money", {**ops.DEFAULTS["money"], "live_min_followers": 2, "hold_days": 0}, users["star"])
    s.commit()
    ops._cache.clear()
    grant_tokens(s, users["fan"], 100_000, "test")
    s.commit()
    yield {"c": TestClient(app), "S": Session, "u": users}
    ops._cache.clear()
    engine.dispose()


def H(env, who):
    return {"X-User": env["u"][who]}


def set_money(env, **kw):
    with env["S"]() as s:
        ops.save(s, "money", {**ops.get("money", s), **kw}, env["u"]["star"])
        s.commit()
    ops._cache.clear()


def set_features(env, **kw):
    with env["S"]() as s:
        ops.save(s, "features", {**ops.get("features", s), **kw}, env["u"]["star"])
        s.commit()
    ops._cache.clear()


def go_live(env):
    return env["c"].post("/api/v1/streams", json={"title": "Hello Lagos"}, headers=H(env, "star"))


def gid(env, name):
    return next(g["id"] for g in env["c"].get("/api/v1/gifts", headers=H(env, "fan")).json()["gifts"] if g["name"] == name)


def test_shop_prices_and_buying(env):
    shop = env["c"].get("/api/v1/gifts", headers=H(env, "fan")).json()
    names = {g["name"]: g for g in shop["gifts"]}
    assert len(names) == 8 and names["Lion"]["price_cents"] == 7000 and names["Lion"]["coins"] == 14000 and names["Castle"]["coins"] == 100000
    rose = names["Rose"]["id"]
    r = env["c"].post(f"/api/v1/gifts/{rose}/buy", json={"quantity": 3}, headers=H(env, "fan"))
    assert r.status_code == 200 and r.json()["coins_spent"] == 60 and r.json()["balance"] == 99_940
    assert r.json()["inventory"] == [{"gift_id": rose, "name": "Rose", "emoji": "🌹", "tier": "small", "quantity": 3}]
    assert env["c"].post(f"/api/v1/gifts/{rose}/buy", json={"quantity": 3}, headers=H(env, "newbie")).status_code == 402   # no coins
    assert env["c"].post(f"/api/v1/gifts/{rose}/buy", json={"quantity": 500}, headers=H(env, "fan")).status_code == 422


def test_who_can_go_live(env):
    assert env["c"].get("/api/v1/streams/eligibility", headers=H(env, "newbie")).json()["ok"] is False
    assert env["c"].post("/api/v1/streams", json={}, headers=H(env, "newbie")).status_code == 403
    set_money(env, live_min_followers=3)
    assert "followers" in env["c"].post("/api/v1/streams", json={}, headers=H(env, "newbie")).json()["detail"]
    set_money(env, live_min_followers=2)
    assert go_live(env).status_code == 200


def test_live_needs_video_keys(env, monkeypatch):
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", "")
    assert go_live(env).status_code == 503


def test_host_and_viewer_get_the_right_passes(env):
    h = go_live(env).json()
    host_claims = jwt.decode(h["token"], settings.LIVEKIT_API_SECRET, algorithms=["HS256"], options={"verify_aud": False})
    assert host_claims["video"]["canPublish"] is True and host_claims["video"]["room"] == f"zuno-{h['stream']['id']}"
    j = env["c"].post(f"/api/v1/streams/{h['stream']['id']}/join", headers=H(env, "fan")).json()
    v = jwt.decode(j["token"], settings.LIVEKIT_API_SECRET, algorithms=["HS256"], options={"verify_aud": False})
    assert v["video"]["canPublish"] is False and j["stream"]["viewers"] == 1
    live = env["c"].get("/api/v1/streams", headers=H(env, "other")).json()
    assert [x["id"] for x in live] == [h["stream"]["id"]] and live[0]["viewers"] == 1 and live[0]["host_username"] == "star"
    env["c"].post(f"/api/v1/streams/{h['stream']['id']}/leave", headers=H(env, "fan"))
    assert env["c"].get("/api/v1/streams", headers=H(env, "other")).json()[0]["viewers"] == 0


def test_blocked_viewer_cannot_join(env):
    sid = go_live(env).json()["stream"]["id"]
    with env["S"]() as s:
        s.add(UserBlock(blocker_id=env["u"]["star"], blocked_id=env["u"]["fan"])); s.commit()
    assert env["c"].post(f"/api/v1/streams/{sid}/join", headers=H(env, "fan")).status_code == 404
    assert env["c"].get("/api/v1/streams", headers=H(env, "fan")).json() == []


def buy(env, name, q=1):
    return env["c"].post(f"/api/v1/gifts/{gid(env, name)}/buy", json={"quantity": q}, headers=H(env, "fan"))


def gift(env, sid, name, q=1):
    return env["c"].post(f"/api/v1/streams/{sid}/gift", json={"gift_id": gid(env, name), "quantity": q}, headers=H(env, "fan"))


def test_gift_commission_is_taken_when_it_is_sent(env):
    sid = go_live(env).json()["stream"]["id"]
    env["c"].post(f"/api/v1/streams/{sid}/join", headers=H(env, "fan"))
    assert gift(env, sid, "Lion").status_code == 409                    # you must own it first
    assert buy(env, "Lion").status_code == 200
    assert gift(env, sid, "Lion").status_code == 200
    assert gift(env, sid, "Lion").status_code == 409                    # it was used up
    e = env["c"].get("/api/v1/earnings", headers=H(env, "star")).json()
    assert e["available_cents"] == 4200 and e["creator_share_pct"] == 60 and e["lifetime_gifts_cents"] == 7000
    with env["S"]() as s:
        row = s.query(GiftSend).one()
        assert (row.value_cents, row.commission_pct, row.creator_cents, row.platform_cents) == (7000, 40, 4200, 2800)
        assert s.get(LiveStream, sid).gifts_cents == 7000
    assert get_balance(env["S"](), env["u"]["fan"]) == 100_000 - 14_000


def test_a_500_dollar_gift(env):
    set_money(env, commission_pct=30)
    sid = go_live(env).json()["stream"]["id"]
    with env["S"]() as s:
        grant_tokens(s, env["u"]["fan"], 100_000, "more"); s.commit()
    assert buy(env, "Castle").status_code == 200
    assert gift(env, sid, "Castle").status_code == 200
    assert env["c"].get("/api/v1/earnings", headers=H(env, "star")).json()["available_cents"] == 35000      # $350 of $500


def test_later_price_and_commission_changes(env):
    sid = go_live(env).json()["stream"]["id"]
    buy(env, "Lion")
    with env["S"]() as s:
        from app.models.monetize import Gift
        s.query(Gift).filter(Gift.name == "Lion").update({"price_cents": 14000}); s.commit()   # admin doubles the price
    set_money(env, commission_pct=10)                                                           # and lowers the commission
    assert gift(env, sid, "Lion").status_code == 200
    with env["S"]() as s:
        row = s.query(GiftSend).one()
        assert row.value_cents == 7000 and row.creator_cents == 6300                             # old price kept, new commission used


def test_cannot_gift_yourself_or_an_ended_live(env):
    h = go_live(env).json()
    sid = h["stream"]["id"]
    env["c"].post(f"/api/v1/gifts/{gid(env, 'Rose')}/buy", json={"quantity": 1}, headers=H(env, "star"))
    end = env["c"].post(f"/api/v1/streams/{sid}/end", headers=H(env, "star"))
    assert end.status_code == 200 and end.json()["minutes"] >= 1
    buy(env, "Rose")
    assert gift(env, sid, "Rose").status_code == 410


def test_dead_host_closes_the_live(env):
    sid = go_live(env).json()["stream"]["id"]
    stream_svc._host_seen[sid] = time.monotonic() - 120
    assert env["c"].get("/api/v1/streams", headers=H(env, "fan")).json() == []
    assert env["c"].post(f"/api/v1/streams/{sid}/join", headers=H(env, "fan")).status_code == 410


def earn(env, cents_gifts="Lion"):
    sid = go_live(env).json()["stream"]["id"]
    buy(env, cents_gifts)
    gift(env, sid, cents_gifts)


def test_withdrawals_full_flow(env):
    earn(env)                                                              # star earned $42.00, no holding days in this test
    c = env["c"]
    body = {"amount_cents": 2000}
    assert c.post("/api/v1/earnings/withdraw", json=body, headers=H(env, "star")).status_code == 503     # cash-out switch is off
    set_features(env, cashout=True)
    assert c.post("/api/v1/earnings/withdraw", json=body, headers=H(env, "star")).status_code == 409     # no bank account yet
    acct = {"bank_name": "GTBank", "account_name": "Star Ade", "account_number": "0123456789"}
    r = c.post("/api/v1/earnings/account", json=acct, headers=H(env, "star"))
    assert r.json()["account_number_masked"] == "******6789" and "0123456789" not in r.text
    assert c.post("/api/v1/earnings/withdraw", json={"amount_cents": 500}, headers=H(env, "star")).status_code == 422   # below the minimum
    assert c.post("/api/v1/earnings/withdraw", json={"amount_cents": 99999}, headers=H(env, "star")).status_code == 409  # more than available
    out = c.post("/api/v1/earnings/withdraw", json=body, headers=H(env, "star")).json()
    assert out["available_cents"] == 2200 and out["withdrawals"][0]["status"] == "pending"
    assert c.post("/api/v1/earnings/withdraw", json=body, headers=H(env, "star")).status_code == 409    # one at a time
    with env["S"]() as s:
        admin = s.get(User, env["u"]["other"])
        wid = s.query(Withdrawal).one().id
        listed = svc.withdrawals_for_admin(s, "pending")
        assert listed[0]["account_number"] == "0123456789" and listed[0]["username"] == "star"
        with pytest.raises(svc.MoneyError):
            svc.decide(s, admin, wid, "reject", "")                             # a reason is required
        assert svc.decide(s, admin, wid, "reject", "Name does not match")["status"] == "rejected"
    e = c.get("/api/v1/earnings", headers=H(env, "star")).json()
    assert e["available_cents"] == 4200 and e["withdrawals"][0]["reference"] == "Name does not match"   # money came back
    c.post("/api/v1/earnings/withdraw", json=body, headers=H(env, "star"))
    with env["S"]() as s:
        admin = s.get(User, env["u"]["other"])
        wid = s.query(Withdrawal).filter(Withdrawal.status == "pending").one().id
        assert svc.decide(s, admin, wid, "approve")["status"] == "approved"
        assert svc.decide(s, admin, wid, "paid", "FLW-TRF-123")["status"] == "paid"
        with pytest.raises(svc.MoneyError):
            svc.decide(s, admin, wid, "reject", "too late")
        ov = svc.overview(s)
        assert ov["gifts_value_cents"] == 7000 and ov["zuno_cents"] == 2800 and ov["creators_cents"] == 4200


def test_new_earnings_are_held(env):
    set_money(env, hold_days=7)
    earn(env)
    set_features(env, cashout=True)
    e = env["c"].get("/api/v1/earnings", headers=H(env, "star")).json()
    assert e["available_cents"] == 0 and e["pending_cents"] == 4200
    env["c"].post("/api/v1/earnings/account", json={"bank_name": "GTBank", "account_name": "Star Ade", "account_number": "0123456789"}, headers=H(env, "star"))
    assert env["c"].post("/api/v1/earnings/withdraw", json={"amount_cents": 2000}, headers=H(env, "star")).status_code == 409
    with env["S"]() as s:
        s.query(EarningsEntry).update({"available_at": datetime.now(timezone.utc) - timedelta(minutes=1)}); s.commit()
    assert env["c"].post("/api/v1/earnings/withdraw", json={"amount_cents": 2000}, headers=H(env, "star")).status_code == 200


def test_coin_packs_follow_the_admin_settings(env):
    assert [p["price_label"] for p in flutterwave.list_usd_packs()] == ["$2.50", "$6.00", "$15.00", "$40.00"]
    set_money(env, coin_packs=[{"coins": 1000, "cents": 499}, {"coins": 100, "cents": 99}])
    packs = flutterwave.list_usd_packs()
    assert [p["coins"] for p in packs] == [100, 1000] or [p["coins"] for p in packs] == [1000, 100]
    assert flutterwave.get_usd_pack(packs[0]["id"]) == packs[0]


def test_coins_cannot_buy_gifts_above_the_limit(env, monkeypatch):
    set_money(env, coin_max_cents=500)
    assert buy(env, "Lion").status_code == 403


def test_premium_price_cannot_be_lowered_by_profile_country(env):
    from types import SimpleNamespace as N
    from app.services.restrict import premium_cents
    ng = N(profile=N(country="NG"))
    with env["S"]() as db:
        assert premium_cents(ng, "monthly", db, "NG") == 100
        assert premium_cents(ng, "monthly", db, "US") == 500
        assert premium_cents(ng, "yearly", db, "AE") == 3500


@pytest.mark.parametrize("card,ok", [("NIGERIA NG", True), ("UNITED STATES US", False)])
def test_flutterwave_premium_checks_the_card_country(env, monkeypatch, card, ok):
    import asyncio
    from app.models.premium import PremiumSubscription
    from app.services import premium

    class Fake:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def get(self, *a, **k):
            tx = {"status": "successful", "tx_ref": "psm_flw_t", "currency": "USD", "amount": 1, "card": {"country": card}}
            return type("R", (), {"json": lambda s: {"data": tx}})()

    monkeypatch.setattr(premium.httpx, "AsyncClient", Fake)
    with env["S"]() as db:
        db.add(PremiumSubscription(user_id="u1", plan="monthly", reference="psm_flw_t", currency="USD", amount_kobo=100, status="pending"))
        db.commit()
        assert asyncio.run(premium.verify_subscription(db, "psm_flw_t"))["ok"] is ok
