"""Trip safety (new tables only; created by create_all on the next start)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Trip(Base):
    """"I am going to X, watch over me." Friends follow the trip and are told if it goes wrong."""
    __tablename__ = "trips"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    dest_name: Mapped[str] = mapped_column(String(80), nullable=False)
    dest_lat: Mapped[float] = mapped_column(Float, nullable=False)
    dest_lng: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    eta_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)      # arrived | manual | replaced
    sos_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    overdue_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TripWatcher(Base):
    """One friend who is watching a trip. Their view of the map is a LiveShare (share_id)."""
    __tablename__ = "trip_watchers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    trip_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    friend_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    share_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
