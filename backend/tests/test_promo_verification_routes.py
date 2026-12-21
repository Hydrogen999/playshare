"""The promote-your-business and account-verification pages.

These used to show "page not found" / fail because (1) the promo and pay routers were
never mounted in main.py and (2) the payment code read settings that config.py did not
define. The first two tests guard against that whole class of mistake.
Run:  pytest tests/test_promo_verification_routes.py -q"""
import os
import pathlib
import re

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./_pytest_unused.db")
os.environ.setdefault("SECRET_KEY", "dev-secret-test")

from fastapi.testclient import TestClient              # noqa: E402

import app.main as main                                # noqa: E402
from app.config import settings                        # noqa: E402
from app.database import Base, SessionLocal, engine    # noqa: E402
from app.deps import get_current_user                  # noqa: E402
from app.models.user import User                       # noqa: E402

APP = pathlib.Path(main.__file__).parent
# Modules nothing imports (old/unused), or that are deliberately switched off:
UNUSED_SETTINGS_FILES = {"services/push.py", "services/storage.py", "routers/console.py"}
NOT_MOUNTED_ON_PURPOSE = {"console"}          # separate admin console (/console-api): off unless you decide to enable it
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64          # a promotion is a VIDEO ad (images are refused by design)


def test_every_setting_the_code_reads_exists_in_config():
    fields = set(type(settings).model_fields)
    missing = {}
    for p in APP.rglob("*.py"):
        rel = p.relative_to(APP).as_posix()
        if rel in UNUSED_SETTINGS_FILES:
            continue
        for name in re.findall(r"\bsettings\.([A-Z][A-Z0-9_]+)", p.read_text()):
            if name not in fields:
                missing.setdefault(name, set()).add(rel)
    assert not missing, f"settings used but not defined in config.py: {missing}"


def test_every_router_file_is_mounted():
    import importlib
    mounted = {getattr(r, "path", None) for r in main.app.routes}
    unmounted = []
    for p in sorted((APP / "routers").glob("*.py")):
        name = p.stem
        if name.startswith("_") or name in NOT_MOUNTED_ON_PURPOSE:
            continue
        mod = importlib.import_module(f"app.routers.{name}")
        router = getattr(mod, "router", None)
        paths = {r.path for r in getattr(router, "routes", [])}
        if paths and not paths <= mounted:
            unmounted.append(name)
    assert not unmounted, f"router files that main.py never mounts (their URLs give 'not found'): {unmounted}"


@pytest.fixture()
def client():
    Base.metadata.create_all(engine)
    with SessionLocal() as s:
        u = User(email="p@x.io", username="probe", password_hash="x")
        s.add(u); s.commit(); uid = u.id
    main.app.dependency_overrides[get_current_user] = lambda: SessionLocal().get(User, uid)
    yield TestClient(main.app, raise_server_exceptions=True)
    main.app.dependency_overrides.pop(get_current_user, None)
    Base.metadata.drop_all(engine)


def test_a_promotion_must_be_a_video(client):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    r = client.post("/api/v1/promo/campaigns", files={"file": ("ad.png", png, "image/png")}, data={
        "business_name": "Mama Put", "title": "Best jollof in Ibadan", "cta_type": "website", "cta_value": "https://example.com", "package": "day"})
    assert r.status_code == 400 and "not allowed" in r.json()["detail"]


def test_promote_page_lists_durations_and_prices(client):
    j = client.get("/api/v1/promo/packages").json()
    days = {p["id"]: p["days"] for p in j["packages"]}
    assert days == {"day": 1, "week": 7, "month": 30, "6months": 180, "year": 365}
    assert all(p["price_label"] and p["per_day_label"] for p in j["packages"])
    assert {c["id"] for c in j["cta_types"]} == {"website", "whatsapp", "call", "maps"}
    assert client.get("/api/v1/promo/campaigns").json() == []


def test_payment_methods_follow_the_configured_keys(client, monkeypatch):
    for k in ("NOWPAYMENTS_API_KEY", "NOWPAYMENTS_IPN_SECRET", "FLW_SECRET_KEY"):
        monkeypatch.setattr(settings, k, "")
    assert client.get("/api/v1/pay/methods").json()["methods"] == []              # no keys: empty, not a crash
    monkeypatch.setattr(settings, "FLW_SECRET_KEY", "flw-test")
    assert [m["id"] for m in client.get("/api/v1/pay/methods").json()["methods"]] == ["card"]
    monkeypatch.setattr(settings, "NOWPAYMENTS_API_KEY", "k")
    monkeypatch.setattr(settings, "NOWPAYMENTS_IPN_SECRET", "s")
    assert [m["id"] for m in client.get("/api/v1/pay/methods").json()["methods"]] == ["usdt", "card"]


def test_create_a_promotion_then_pay_without_a_gateway_is_a_clear_error(client, monkeypatch):
    for k in ("NOWPAYMENTS_API_KEY", "NOWPAYMENTS_IPN_SECRET", "FLW_SECRET_KEY"):
        monkeypatch.setattr(settings, k, "")
    r = client.post("/api/v1/promo/campaigns", files={"file": ("ad.mp4", MP4, "video/mp4")}, data={
        "business_name": "Mama Put", "title": "Best jollof in Ibadan", "cta_type": "website",
        "cta_value": "https://example.com", "package": "week", "countries": "NG"})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    assert [c["id"] for c in client.get("/api/v1/promo/campaigns").json()] == [cid]
    r = client.post(f"/api/v1/promo/campaigns/{cid}/pay", json={"method": "card"})
    assert r.status_code in (400, 422, 503) and r.json()["detail"], r.text       # a message, never a 500
    assert client.delete(f"/api/v1/promo/campaigns/{cid}").status_code == 200


def test_verification_needs_50k_followers(client, monkeypatch):
    for k in ("NOWPAYMENTS_API_KEY", "NOWPAYMENTS_IPN_SECRET", "FLW_SECRET_KEY"):
        monkeypatch.setattr(settings, k, "")
    st = client.get("/api/v1/verification/status").json()
    assert st["min_followers"] == 50_000 and st["eligible"] is False and "50,000" in st["followers_note"]
    r = client.post("/api/v1/verification/applications", json={
        "full_name": "Test User", "username": "probe", "category": "content_creator",
        "reason": "I publish daily videos about Ibadan food culture."})
    assert r.status_code == 403 and "50,000" in r.json()["detail"], r.text


def test_verification_page_loads_and_an_application_can_be_started(client, monkeypatch):
    from app.services import verification_rules as rules
    monkeypatch.setattr(rules, "MIN_FOLLOWERS", 0)          # this test is about the flow, not the follower rule
    for k in ("NOWPAYMENTS_API_KEY", "NOWPAYMENTS_IPN_SECRET", "FLW_SECRET_KEY"):
        monkeypatch.setattr(settings, k, "")
    st = client.get("/api/v1/verification/status")
    assert st.status_code == 200, st.text
    assert st.json()["can_apply"] is True and st.json()["payments_enabled"] is False
    r = client.post("/api/v1/verification/applications", json={
        "full_name": "Test User", "username": "probe", "category": "content_creator",
        "reason": "I publish daily videos about Ibadan food culture."})
    assert r.status_code == 200, r.text
    st = client.get("/api/v1/verification/status").json()
    assert st["can_apply"] is False                                                  # one active application at a time
    monkeypatch.setattr(settings, "FLW_SECRET_KEY", "flw-test")
    assert client.get("/api/v1/verification/status").json()["payments_enabled"] is True
