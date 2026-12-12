from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class UserSecurity(Base):
    """Per-account security state. `tokens_valid_after`: login tokens issued before this
    moment are refused (set by "log out everywhere" and by password reset)."""
    __tablename__ = "user_security"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tokens_valid_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
