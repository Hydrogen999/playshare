"""Gifts, creator earnings, withdrawals and live streams (new tables only; created on the next start)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Gift(Base):
    """One gift in the shop. The admin sets the price in US cents; the app shows it in coins."""
    __tablename__ = "gifts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    emoji: Mapped[str] = mapped_column(String(16), nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    tier: Mapped[str] = mapped_column(String(8), default="small", nullable=False)       # small | big | epic (animation size)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class GiftLot(Base):
    """Gifts a person owns. Kept per price paid, so a later price change can never change what a gift is worth."""
    __tablename__ = "gift_lots"
    __table_args__ = (UniqueConstraint("user_id", "gift_id", "unit_cents", name="uq_gift_lot"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    gift_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    unit_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class GiftSend(Base):
    __tablename__ = "gift_sends"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    sender_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    receiver_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    stream_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    gift_id: Mapped[str] = mapped_column(String(36), nullable=False)
    gift_name: Mapped[str] = mapped_column(String(40), nullable=False)
    emoji: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    value_cents: Mapped[int] = mapped_column(Integer, nullable=False)       # what the gift was worth
    commission_pct: Mapped[int] = mapped_column(Integer, nullable=False)    # the commission at that moment
    creator_cents: Mapped[int] = mapped_column(Integer, nullable=False)     # what the creator received
    platform_cents: Mapped[int] = mapped_column(Integer, nullable=False)    # what Zuno kept
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class EarningsEntry(Base):
    """The creator's money book. +gift earnings (can be withdrawn after the holding days), -withdrawal, +reversal."""
    __tablename__ = "earnings_entries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)           # gift | withdrawal | reversal | adjust
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ref_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    note: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class PayoutAccount(Base):
    """Where a creator wants to be paid. Only the creator and a payouts admin can see the full number."""
    __tablename__ = "payout_accounts"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    bank_name: Mapped[str] = mapped_column(String(80), nullable=False)
    account_name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_number: Mapped[str] = mapped_column(String(24), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class Withdrawal(Base):
    __tablename__ = "withdrawals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True, nullable=False)   # pending | approved | paid | rejected
    bank_name: Mapped[str] = mapped_column(String(80), nullable=False)
    account_name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_number: Mapped[str] = mapped_column(String(24), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)      # transfer reference, or the reason for a rejection
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class LiveStream(Base):
    __tablename__ = "live_streams"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    host_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    room: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    peak_viewers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    gifts_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)     # total value of gifts received
    creator_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)   # what the creator earned from them
