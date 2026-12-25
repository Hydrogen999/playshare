"""Help requests. No sign-in needed, because people who are locked out need help too."""
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.support import SupportMessage

router = APIRouter(prefix="/api/v1/support", tags=["support"])
TOPICS = ("Account", "Payment", "Withdrawal", "Report abuse", "Other")


@router.post("")
def send(data: dict, db: Session = Depends(get_db)):
    email, text = str(data.get("email", "")).strip().lower(), str(data.get("message", "")).strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120 or not 10 <= len(text) <= 2000:
        raise HTTPException(400, "Enter a valid email and a message of 10 to 2000 characters.")
    day = db.query(SupportMessage).filter(SupportMessage.created_at >= datetime.now(timezone.utc) - timedelta(days=1))
    if day.filter(SupportMessage.email == email).count() >= 3 or day.count() >= 500:     # stops flooding
        raise HTTPException(429, "Too many messages today. Please try again tomorrow.")
    topic = data.get("topic") if data.get("topic") in TOPICS else "Other"
    db.add(SupportMessage(email=email, topic=topic, message=text))
    db.commit()
    return {"ok": True}
