from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.database import Base
from app.models.user import User
from app.services import sounds


def test_other_accounts_see_shared_sounds_only():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i in ("a", "b"):
            db.add(User(id=i, username=i, email=f"{i}@x.test", password_hash="x"))
        for t, v in (("open", "public"), ("secret", "private")):
            db.add(sounds.Sound(owner_id="a", title=t, media_url="/m/" + t, visibility=v))
        db.commit()
        other = db.get(User, "b")
        assert [r["title"] for r in sounds.list_sounds(db, other, "community")] == ["open"]
