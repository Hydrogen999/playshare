"""Payments and revenue (new tables only)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Checkout(Base):
    """One attempt to pay for something. The server decides the price; the app only chooses what to buy."""
    __tablename__ = "checkouts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)               # premium | ads
    ref: Mapped[str] = mapped_column(String(64), nullable=False)                # plan id or campaign id
    provider: Mapped[str] = mapped_column(String(16), nullable=False)           # nowpayments | flutterwave
    provider_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    pay_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)          # US cents
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True, nullable=False)  # pending|paid|failed|underpaid
    meta: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RevenueEvent(Base):
    """Every dollar that came in (positive) or went back out (negative refunds)."""
    __tablename__ = "revenue_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    kind: Mapped[str] = mapped_column(String(14), index=True, nullable=False)   # premium|ads|verification|refund
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    ref: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
