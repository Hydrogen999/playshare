from datetime import datetime, timezone

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PlayIntent(Base):
    """What a person set out to buy, so an interrupted payment can still be delivered."""
    __tablename__ = "play_intents"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    ref: Mapped[str] = mapped_column(String(80))


class PlayRefund(Base):
    """A refunded Play purchase. Until an admin clears it, the account cannot spend or withdraw."""
    __tablename__ = "play_refunds"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    taken_back: Mapped[str] = mapped_column(String(200), default="")
    cleared: Mapped[str] = mapped_column(String(36), default="", index=True)  # admin id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class PlayPurchase(Base):
    """Each Google Play purchase is used once; the token's hash is the key."""
    __tablename__ = "market_play_purchases"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
