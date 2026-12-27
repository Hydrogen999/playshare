from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, String

from app.database import Base


class ReelWatch(Base):
    """How much of a video someone watched, best time so far. 1.0 = once through, 2.0 = twice."""
    __tablename__ = "reel_watch"
    reel_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True, index=True)
    ratio = Column(Float, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
