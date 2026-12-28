from datetime import datetime, timezone

from app.database import SessionLocal
from app.models.engagement import UserDay

_seen: set = set()      # saves a database look on every request


def mark(user_id: str) -> None:
    day = datetime.now(timezone.utc).date().isoformat()
    key = (str(user_id), day)
    if key in _seen:
        return
    try:
        with SessionLocal() as db:
            if not db.get(UserDay, key):
                db.add(UserDay(user_id=key[0], day=day))
                db.commit()
        if len(_seen) > 50000:
            _seen.clear()
        _seen.add(key)
    except Exception:       # counting must never break a request
        pass
