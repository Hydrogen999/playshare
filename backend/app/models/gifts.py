"""Gift shop tables. New tables, so create_all() adds them on the next start."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class _Row:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    gift_id: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class GiftPurchase(_Row, Base):
    __tablename__ = "gift_purchases"
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_ref: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)


class GiftSend(_Row, Base):
    __tablename__ = "gift_sends"
    sender_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    creator_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    commission_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    creator_cents: Mapped[int] = mapped_column(Integer, nullable=False)
