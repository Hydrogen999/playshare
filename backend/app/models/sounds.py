"""Sounds: audio that people upload or record and use as the background of a Reel
(like Snapchat / TikTok sounds). NEW tables only."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Sound(Base):
    __tablename__ = "sounds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    media_url: Mapped[str] = mapped_column(String(120), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="upload", nullable=False)       # upload | recorded
    visibility: Mapped[str] = mapped_column(String(8), default="private", nullable=False)   # private | public
    status: Mapped[str] = mapped_column(String(8), default="ok", nullable=False)            # ok | flagged | removed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class SoundSave(Base):
    __tablename__ = "sound_saves"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    ref: Mapped[str] = mapped_column(String(44), primary_key=True)          # 'sound:<id>' or 'track:<id>'
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class ReelSound(Base):
    """Which sound a Reel uses (for the 'Original sound' label, Recents and Trending)."""
    __tablename__ = "reel_sounds"

    reel_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    ref: Mapped[str] = mapped_column(String(44), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
