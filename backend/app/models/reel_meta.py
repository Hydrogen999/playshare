"""Extra Reel data: category, hashtags, tagged users, audience, cover.

These are all NEW tables, so Base.metadata.create_all() adds them on the next
start without touching the existing `reels` table or any existing data. A Reel
with no row in `reel_meta` behaves exactly as before (public, no category).
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ReelMeta(Base):
    __tablename__ = "reel_meta"

    reel_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    category: Mapped[str | None] = mapped_column(String(20), index=True, nullable=True)
    visibility: Mapped[str] = mapped_column(String(10), default="public", nullable=False)   # public | followers | private
    cover_url: Mapped[str | None] = mapped_column(String(120), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ReelHashtag(Base):
    __tablename__ = "reel_hashtags"

    reel_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tag: Mapped[str] = mapped_column(String(30), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class ReelTag(Base):
    """`tagged_by` tagged `tagged_user_id` in a reel. One row per (reel, person):
    once someone removes or reports a tag the row stays (status != active) so the
    same person cannot be tagged again in that reel."""
    __tablename__ = "reel_tags"
    __table_args__ = (UniqueConstraint("reel_id", "tagged_user_id", name="uq_reel_tag"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    reel_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    tagged_user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    tagged_by: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="active", nullable=False)   # active | removed | reported
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class ReelTagSetting(Base):
    """Who may tag this user. No row = everyone."""
    __tablename__ = "reel_tag_settings"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    who_can_tag: Mapped[str] = mapped_column(String(10), default="everyone", nullable=False)   # everyone | friends | nobody


class MusicTrack(Base):
    """Licensed background music. Only an admin can add tracks, and each one
    must record its license, so the app never offers audio nobody has cleared."""
    __tablename__ = "music_tracks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    artist: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    license: Mapped[str] = mapped_column(String(120), nullable=False)
    media_url: Mapped[str] = mapped_column(String(120), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
