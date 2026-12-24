from app.services import access
def test_nine_to_one(monkeypatch):
    monkeypatch.setattr(access, "countries", lambda db, ids: {i: ("US" if i == "me" or i.startswith("u") else "NG") for i in ids})
    out = access.local_first(None, "me", [f"n{i}" for i in range(20)] + [f"u{i}" for i in range(20)], lambda i: i)
    assert sum(x.startswith("u") for x in out[:10]) == 9 and len(out) == 40


def test_local_users_and_latest_country():
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    import app.main  # noqa: F401  registers every table
    from app.database import Base
    from app.models.access_event import AccessEvent
    from app.models.user import User

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    old = datetime.now(timezone.utc) - timedelta(days=900)
    with Session(engine) as db:
        for i, seen in (("me", ["US"]), ("near", ["NG", "US"]), ("far", ["US", "NG"])):
            db.add(User(id=i, username=i, email=f"{i}@x.test", password_hash="x", created_at=old))
            db.add_all([AccessEvent(user_id=i, ip="1", country=c, device="d", action="GET /") for c in seen])
        db.commit()
        assert access.local_users(db, "me", {"me"}, 10) == ["near"]
        assert access.countries(db, ["near", "far"]) == {"near": "US", "far": "NG"}


def test_records_download_runs():
    from types import SimpleNamespace as N
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.database import Base
    from app.models.user import User
    from app.routers.admin_money import records

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id="u", username="sam", email="s@x.test", password_hash="x"))
        db.commit()
        out = records("@sam", ctx=N(require_fresh=lambda: None, user=N(id="admin")), db=db)
        assert out["account"]["email"] == "s@x.test" and out["connections"] == []
        assert "password" not in str(out)
