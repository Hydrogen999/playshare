"""Business advertising (new tables only)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AdCampaign(Base):
    __tablename__ = "ad_campaigns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    advertiser_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    business_name: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    media_url: Mapped[str] = mapped_column(String(120), nullable=False)
    cta_type: Mapped[str] = mapped_column(String(10), nullable=False)           # website | whatsapp | call | maps
    cta_value: Mapped[str] = mapped_column(String(300), nullable=False)
    cta_url: Mapped[str] = mapped_column(String(400), nullable=False)
    countries: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # [] = worldwide
    package: Mapped[str] = mapped_column(String(10), nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    # awaiting_payment -> pending_review -> live (approved) -> ended | rejected | cancelled
    status: Mapped[str] = mapped_column(String(16), default="awaiting_payment", index=True, nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refund_state: Mapped[str] = mapped_column(String(8), default="none", index=True, nullable=False)   # none | due | done
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skips: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class AdEvent(Base):
    __tablename__ = "ad_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)               # impression | complete | skip | click
    placement: Mapped[str] = mapped_column(String(8), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
