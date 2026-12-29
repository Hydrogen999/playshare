"""Test helper until the admin page has a Market section.
  python -m scripts.market_approve                 lists waiting shops
  python -m scripts.market_approve "Shop name"     approves that shop
Run it from the backend folder. It uses the DATABASE_URL in your settings."""
import sys

from app import models  # noqa: F401
from app.database import SessionLocal
from app.models.market import Shop

with SessionLocal() as db:
    if len(sys.argv) < 2:
        for s in db.query(Shop).filter(Shop.status == "pending"):
            print(f"{s.name} | {s.country} {s.state} | {s.about}")
    else:
        n = db.query(Shop).filter(Shop.name == sys.argv[1]).update({"status": "approved"})
        db.commit()
        print(f"Approved {n} shop(s).")
