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


class ChallengeSent(Base):
    """One row per day, so the reminder can never go out twice."""
    __tablename__ = "challenge_sent"
    day = Column(String(10), primary_key=True)
    phones = Column(Float, nullable=False, default=0)


class UserDay(Base):
    """One row for each day (UTC) a person used the app. This is what retention is worked out from."""
    __tablename__ = "user_days"
    user_id = Column(String(36), primary_key=True)
    day = Column(String(10), primary_key=True, index=True)


class SupporterLevel(Base):
    """Amounts set on the admin page. Until then the built-in ones are used."""
    __tablename__ = "supporter_levels"
    name = Column(String(10), primary_key=True)
    cents = Column(Float, nullable=False)
