"""Heavily reported accounts get a 1-day hold until an admin reviews them."""
from datetime import datetime, timedelta, timezone

from app.models.coin_alert import CoinAlert
from app.models.ops import Sanction
from app.models.safety import UserReport
from app.models.user import User
from app.services import ops

# Reporters must be different people, each with an account at least 7 days old.


def check(db, user_id):
    now = datetime.now(timezone.utc)
    r = ops.get("restrictions", db)
    u = db.get(User, user_id) if user_id else None
    if u is None or u.role == "admin":
        return
    n = (db.query(UserReport.reporter_id).join(User, User.id == UserReport.reporter_id)
         .filter(UserReport.reported_user_id == user_id, UserReport.status == "open",
                 UserReport.created_at >= now - timedelta(days=1), User.created_at <= now - timedelta(days=7))
         .distinct().count())
    recent = db.query(Sanction).filter(Sanction.user_id == user_id, Sanction.kind == "suspension",
                                       Sanction.created_at >= now - timedelta(days=7)).first()
    if n < r["report_reporters"] or recent:     # never re-suspend after an admin has already dealt with it
        return
    why = f"Auto hold: reported by {n} people in 24 hours"
    db.add(Sanction(user_id=user_id, kind="suspension", reason=why, admin_id=None, expires_at=now + timedelta(hours=r["report_hold_hours"])))
    db.add(CoinAlert(user_id=user_id, amount=0, reason=why))
    db.commit()
