from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PayoutTransfer(Base):
    __tablename__ = "payout_transfers"
    withdrawal_id: Mapped[str] = mapped_column(String(36), primary_key=True)   # one send per withdrawal
    flw_id: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(10))       # sending | sent | unknown | done
    amount_local: Mapped[int] = mapped_column(default=0)
