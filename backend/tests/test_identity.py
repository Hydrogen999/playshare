from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.database import Base
from app.models.identity import Identity
from app.services import identity


def test_identity_and_payout_name():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        name, phone, country = identity.clean(db, "Ada  Obi Okafor", "+234 801 234 5678")
        assert country == "NG"
        db.add(Identity(user_id="u", real_name=name, phone=phone, phone_country=country, ip_country="NG"))
        db.commit()
        assert identity.payout_problem(db, "u", "OKAFOR ADA") is None
        assert identity.payout_problem(db, "u", "John Okafor")
        assert identity.payout_problem(db, "other", "Ada Okafor")
