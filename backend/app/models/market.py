import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _id() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Shop(Base):
    __tablename__ = "market_shops"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    name: Mapped[str] = mapped_column(String(60))
    about: Mapped[str] = mapped_column(Text)
    country: Mapped[str] = mapped_column(String(2), index=True)
    state: Mapped[str] = mapped_column(String(40))
    reg_number: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)  # pending|approved|rejected
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Product(Base):
    __tablename__ = "market_products"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    shop_id: Mapped[str] = mapped_column(String(36), ForeignKey("market_shops.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(20), index=True)
    price: Mapped[int] = mapped_column(Integer)  # whole units of the shop's currency (naira for Nigeria)
    image_url: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MarketSettings(Base):
    """One row (id=1). The fee stays off until an admin switches it on."""
    __tablename__ = "market_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    fee_on: Mapped[bool] = mapped_column(Boolean, default=False)
    fee_on_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    monthly_fee: Mapped[int] = mapped_column(Integer, default=0)  # naira
    free_months: Mapped[int] = mapped_column(Integer, default=12)
    pay_to: Mapped[str] = mapped_column(String(300), default="")


class ShopBilling(Base):
    __tablename__ = "market_billing"
    shop_id: Mapped[str] = mapped_column(String(36), ForeignKey("market_shops.id", ondelete="CASCADE"), primary_key=True)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    paid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MarketPayment(Base):
    __tablename__ = "market_payments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    admin_id: Mapped[str] = mapped_column(String(36))
    months: Mapped[int] = mapped_column(Integer)
    amount: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ShopAccount(Base):
    __tablename__ = "market_accounts"
    shop_id: Mapped[str] = mapped_column(String(36), ForeignKey("market_shops.id", ondelete="CASCADE"), primary_key=True)
    bank: Mapped[str] = mapped_column(String(60))
    number: Mapped[str] = mapped_column(String(34))
    holder: Mapped[str] = mapped_column(String(80))


class Order(Base):
    __tablename__ = "market_orders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    seller_id: Mapped[str] = mapped_column(String(36), index=True)
    buyer_id: Mapped[str] = mapped_column(String(36), index=True)
    product_name: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    address: Mapped[str] = mapped_column(String(300))
    phone: Mapped[str] = mapped_column(String(20))
    account: Mapped[str] = mapped_column(String(200))  # copied at order time
    status: Mapped[str] = mapped_column(String(20), default="awaiting_payment", index=True)
    paid_amount: Mapped[int] = mapped_column(Integer, default=0)
    receipt_url: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Review(Base):
    __tablename__ = "market_reviews"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)  # one review per order
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    buyer_id: Mapped[str] = mapped_column(String(36))
    product_name: Mapped[str] = mapped_column(String(80))
    stars: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ShopReport(Base):
    __tablename__ = "market_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    reporter_id: Mapped[str] = mapped_column(String(36))
    reason: Mapped[str] = mapped_column(String(300))
    open: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ShopBadge(Base):
    __tablename__ = "market_badges"
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ShopDocument(Base):
    """Seller ID files. Kept in the database, never under /media: only admins can read them."""
    __tablename__ = "market_documents"
    shop_id: Mapped[str] = mapped_column(String(36), ForeignKey("market_shops.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)  # id|selfie|cac
    mime: Mapped[str] = mapped_column(String(40))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SavedItem(Base):
    __tablename__ = "market_saved"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(4), primary_key=True)  # cart|wish
    quantity: Mapped[int] = mapped_column(Integer, default=1)


class ShopFollow(Base):
    __tablename__ = "market_follows"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)
