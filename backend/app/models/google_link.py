from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class GoogleLink(Base):
    __tablename__ = "google_links"
    sub: Mapped[str] = mapped_column(String(64), primary_key=True)  # Google's permanent user id
    user_id: Mapped[str] = mapped_column(String(36), index=True)
