"""Where a media file lives when it is hosted on Cloudinary instead of in the
database. NEW tables only, so nothing existing changes."""

from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CloudMedia(Base):
    """`id` is the same 32-hex id used in /media/<id>.<ext>, so every existing link keeps working."""
    __tablename__ = "cloud_media"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(120), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(10), nullable=False)      # image | video | raw
    url: Mapped[str] = mapped_column(String(400), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class CloudDeleteQueue(Base):
    """Cloudinary files waiting to be deleted. A queue (not a direct call) so a
    network hiccup never leaves files behind: the job simply tries again."""
    __tablename__ = "cloud_delete_queue"

    public_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    resource_type: Mapped[str] = mapped_column(String(10), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
