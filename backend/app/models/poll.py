from sqlalchemy import JSON, Column, Integer, String

from app.database import Base


class GroupPoll(Base):
    __tablename__ = "group_polls"
    message_id = Column(String(36), primary_key=True)
    group_id = Column(String(36), index=True, nullable=False)
    question = Column(String(200), nullable=False)
    options = Column(JSON, nullable=False)


class GroupPollVote(Base):
    __tablename__ = "group_poll_votes"
    message_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True)
    choice = Column(Integer, nullable=False)
