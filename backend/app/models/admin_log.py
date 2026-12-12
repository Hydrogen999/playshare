import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class LoginEvent(Base):
    """Which IP address an account used (sign-up, login, chat connection).
    Only administrators can read it. Rows older than 180 days are deleted."""
    __tablename__ = "login_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    ip: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    forwarded: Mapped[str] = mapped_column(String(255), default="", nullable=False)   # full proxy chain, for checking spoofing
    user_agent: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    event: Mapped[str] = mapped_column(String(12), default="login", nullable=False)   # register | login | connect
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class AdminAction(Base):
    """A record of what each administrator did (bans, unbans...). Cannot be edited from the dashboard."""
    __tablename__ = "admin_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    admin_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    details: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
