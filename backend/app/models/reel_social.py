from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, String

from app.database import Base


class ReelRepost(Base):
    __tablename__ = "reel_reposts"
    reel_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True)


class ReelDuet(Base):
    __tablename__ = "reel_duets"
    reel_id = Column(String(36), primary_key=True)
    source_id = Column(String(36), nullable=False)


class ReelDuetOff(Base):
    __tablename__ = "reel_duet_off"
    reel_id = Column(String(36), primary_key=True)


class ReelSaved(Base):
    __tablename__ = "reel_saved"
    reel_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class ReelRepostTime(Base):
    """When each repost happened. A separate table so existing databases need no migration."""
    __tablename__ = "reel_repost_times"
    reel_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
