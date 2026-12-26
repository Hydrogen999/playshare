from sqlalchemy import Column, String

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
