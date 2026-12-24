import uuid

from sqlalchemy import Boolean, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class CountryBattle(Base):
    __tablename__ = "country_battles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    title: Mapped[str] = mapped_column(String(80))
    game: Mapped[str] = mapped_column(String(30))
    country_a: Mapped[str] = mapped_column(String(2))
    country_b: Mapped[str] = mapped_column(String(2))
    coins: Mapped[int] = mapped_column(Integer)
    gift_id: Mapped[str] = mapped_column(String(36), default="")
    winner_id: Mapped[str] = mapped_column(String(36), default="")     # set once, when the prize is paid


class BattleEntry(Base):
    __tablename__ = "battle_entries"
    battle_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    country: Mapped[str] = mapped_column(String(2))
    picked: Mapped[bool] = mapped_column(Boolean, default=False)
