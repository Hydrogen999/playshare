"""Disappearing snaps (new table only; created by create_all on the next start)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Snap(Base):
    """A photo or video sent to one friend. The bytes are deleted from the server once it has been viewed."""
    __tablename__ = "snaps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    sender_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    recipient_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)           # image | video
    mime: Mapped[str] = mapped_column(String(40), nullable=False)
    seconds: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # NULL once gone
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    view_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
