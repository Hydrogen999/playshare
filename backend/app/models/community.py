from sqlalchemy import Column, String

from app.database import Base


class Community(Base):
    """A chat group that anyone can find and join."""
    __tablename__ = "communities"
    group_id = Column(String(36), primary_key=True)
    category = Column(String(20), index=True, nullable=False)
    description = Column(String(200), nullable=False, default="")


class CommunityBan(Base):
    __tablename__ = "community_bans"
    group_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True)


class CommunityAdminsOnly(Base):
    """A row here means only the creator may post. A new table, so no migration is needed."""
    __tablename__ = "community_admins_only"
    group_id = Column(String(36), primary_key=True)


class CommunityProfile(Base):
    __tablename__ = "community_profiles"
    group_id = Column(String(36), primary_key=True)
    rules = Column(String(1000), nullable=False, default="")
    pinned_id = Column(String(36), nullable=True)
    photo_url = Column(String(255), nullable=True)
    verified = Column(String(1), nullable=False, default="0")


class CommunityCoAdmin(Base):
    __tablename__ = "community_co_admins"
    group_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True)


class GroupMute(Base):
    """This person doesn't want notifications or ringing from this group or community."""
    __tablename__ = "group_mutes"
    group_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), primary_key=True)
