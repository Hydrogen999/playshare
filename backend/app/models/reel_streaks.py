import uuid
from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Date, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ReelShare(Base):
    """One Reel sent from one person to another inside the app (a chat message with a Reel card)."""
    __tablename__ = "reel_shares"
    __table_args__ = (UniqueConstraint("sender_id", "recipient_id", "reel_id", name="uq_reel_share"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    sender_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    recipient_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    reel_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    pair_key: Mapped[str] = mapped_column(String(73), index=True, nullable=False)
    counted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)   # did it count toward the streak?
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class ReelStreak(Base):
    """The Reels streak of one pair of friends (one row per pair, both directions)."""
    __tablename__ = "reel_streaks"

    pair_key: Mapped[str] = mapped_column(String(73), primary_key=True)
    user_a: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    user_b: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    best: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_day: Mapped[date | None] = mapped_column(Date, nullable=True)                 # UTC day of the last finished exchange
    half_sender: Mapped[str | None] = mapped_column(String(36), nullable=True)         # who shared first in the open exchange
    half_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
