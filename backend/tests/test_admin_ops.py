"""Rules for the admin tools: settings validation, version compare, permissions."""
import pytest

from app.services import admin_rbac as rb
from app.services import ops


def test_version_compare():
    assert ops.parse_version("1.10.0") > ops.parse_version("1.9.9")
    assert ops.parse_version("2") < ops.parse_version("2.0.1")
    assert ops.parse_version("junk") == ()


def test_prices_validation():
    ok = dict(ops.DEFAULTS["prices"])
    assert ops.validate("prices", ok) == ok
    for bad in ({"verification_cents": 5}, {"daily_rewards": [1, 2, 3]}, {"daily_rewards": [1, 2, 3, 4, 5, 6, -1]},
                {"streak_restore_cost": 10**6}, {"premium_monthly_kobo": "abc"}):
        with pytest.raises(ValueError):
            ops.validate("prices", {**ok, **bad})


def test_version_group_rules():
    ok = {"min_android": "1.2.0", "latest_android": "1.3.0", "update_url": "https://x.co/a.apk", "message": ""}
    assert ops.validate("version", ok)["min_android"] == "1.2.0"
    with pytest.raises(ValueError):
        ops.validate("version", {**ok, "min_android": "2.0.0"})        # minimum above latest
    with pytest.raises(ValueError):
        ops.validate("version", {**ok, "update_url": "http://insecure"})
    with pytest.raises(ValueError):
        ops.validate("version", {**ok, "min_android": "abc"})


def test_banner_and_limits():
    with pytest.raises(ValueError):
        ops.validate("banner", {"on": True, "text": "  "})
    assert ops.validate("banner", {"on": False, "text": "", "level": "weird"})["level"] == "info"
    with pytest.raises(ValueError):
        ops.validate("limits", {"reel_max_seconds": 1, "reels_per_day": 5, "strikes_to_suspend": 3, "auto_suspend_days": 7})
    with pytest.raises(ValueError):
        ops.validate("nope", {})


def test_features_default_on_and_unknown_keys_ignored():
    assert ops.validate("features", {"calls": False}) == {"calls": False, "word_battle": False, "sounds": False, "live_location": False, "snaps": False, "trips": False, "gifts": False, "live": False, "cashout": False}
    assert ops._merge("features", {"calls": False, "evil": 1}) == {"calls": False, "word_battle": True, "sounds": True, "live_location": True, "snaps": True, "trips": True, "gifts": True, "live": True, "cashout": False}


def test_role_permissions():
    sa, ad, mo, su, an = (rb.perms_for(r) for r in ("super_admin", "admin", "moderator", "support", "analyst"))
    for p in ("content.moderate", "settings.write", "partners.grant", "announce.send", "payments.refund", "verification.grant"):
        assert p in sa and p in ad
    assert {"content.moderate", "users.sanction", "discovery.manage"} <= mo
    assert not ({"settings.write", "partners.grant", "announce.send", "payments.refund", "verification.grant"} & mo)
    assert not ({"content.read", "settings.read", "payments.read", "health.read"} & su)
    assert an == {"overview.read", "sessions.own"}           # analysts see totals only: no payments list (it names people)
    assert all(p in rb.PERMS for r in rb.MATRIX.values() for p in r)             # no typos in the matrix
