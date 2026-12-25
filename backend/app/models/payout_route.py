from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PayoutRoute(Base):
    """Which Flutterwave bank the saved payout account belongs to."""
    __tablename__ = "payout_routes"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    country: Mapped[str] = mapped_column(String(2))
    bank_code: Mapped[str] = mapped_column(String(20))
    branch_code: Mapped[str] = mapped_column(String(20), default="")
    account_number: Mapped[str] = mapped_column(String(40))
