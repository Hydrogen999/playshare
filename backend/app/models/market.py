import uuid
from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, LargeBinary, String, Text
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


class Deal(Base):
    """A flash sale on one product."""
    __tablename__ = "market_deals"
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sale_price: Mapped[int] = mapped_column(Integer)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CollectionItem(Base):
    __tablename__ = "market_collections"
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(40), index=True)


class Coupon(Base):
    __tablename__ = "market_coupons"
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    percent: Mapped[int] = mapped_column(Integer)
    max_uses: Mapped[int] = mapped_column(Integer)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CouponUse(Base):
    __tablename__ = "market_coupon_uses"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(20))
    buyer_id: Mapped[str] = mapped_column(String(36))


class ShopIdentity(Base):
    __tablename__ = "market_identities"
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    id_number: Mapped[str] = mapped_column(String(30))
    phone: Mapped[str] = mapped_column(String(20))


class Blocked(Base):
    """Details taken from blocked shops, so the person cannot open another one with them."""
    __tablename__ = "market_blocklist"
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)  # id|phone|account|cac
    value: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)


class PodShop(Base):
    __tablename__ = "market_pod_shops"
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class MarketRules(Base):
    __tablename__ = "market_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    new_limit: Mapped[int] = mapped_column(Integer, default=20000)  # max order for new sellers, 0 = no limit


class Stock(Base):
    """No row, or quantity None, means unlimited. A release date in the future means pre-order."""
    __tablename__ = "market_stock"
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    release_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class OrderItem(Base):
    __tablename__ = "market_order_items"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(36))
    release_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class RestockAlert(Base):
    __tablename__ = "market_restock_alerts"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class Storefront(Base):
    __tablename__ = "market_storefronts"
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    cover_url: Mapped[str] = mapped_column(String(120))


class ProductMedia(Base):
    """Extra photos and the video. The first photo stays on the product itself."""
    __tablename__ = "market_media"
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(5))  # image|video


class PostProduct(Base):
    """A product shown with a Buy button on a lifestyle post or a reel."""
    __tablename__ = "market_post_products"
    post_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(36))


class BuyerRating(Base):
    __tablename__ = "market_buyer_ratings"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    buyer_id: Mapped[str] = mapped_column(String(36), index=True)
    stars: Mapped[int] = mapped_column(Integer)


class Features(Base):
    """One row. Both stay off until an admin switches them on."""
    __tablename__ = "market_features"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    digital: Mapped[bool] = mapped_column(Boolean, default=False)
    gifts: Mapped[bool] = mapped_column(Boolean, default=False)


class DigitalFile(Base):
    __tablename__ = "market_files"
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    ext: Mapped[str] = mapped_column(String(4))
    data: Mapped[bytes] = mapped_column(LargeBinary)


class GiftProduct(Base):
    __tablename__ = "market_gift_products"
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    value: Mapped[int] = mapped_column(Integer)


class GiftCard(Base):
    __tablename__ = "market_gift_cards"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(36))
    order_id: Mapped[str] = mapped_column(String(36), unique=True)  # the order that bought it
    balance: Mapped[int] = mapped_column(Integer)


class GiftUse(Base):
    __tablename__ = "market_gift_uses"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column(Integer)


class Receipt(Base):
    """Payment receipts live in the database, never on a public link."""
    __tablename__ = "market_receipts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    uploader_id: Mapped[str] = mapped_column(String(36))
    order_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    mime: Mapped[str] = mapped_column(String(40))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Sale(Base):
    """Feeds the seller's monthly total. Only this month and last month are kept."""
    __tablename__ = "market_sales"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class FeePeriod(Base):
    """Free for all for `app_months` from launch; after that each new seller gets `trial_months`."""
    __tablename__ = "market_fee_period"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    launch_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    app_months: Mapped[int] = mapped_column(Integer, default=12)
    trial_months: Mapped[int] = mapped_column(Integer, default=1)


class MarketDM(Base):
    """Marks a direct message as market chat, so it never shows in personal chats."""
    __tablename__ = "market_chat_messages"
    message_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class CountryLock(Base):
    """The country Zuno detected for a user. The user cannot edit it."""
    __tablename__ = "market_country_locks"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    changed_on: Mapped[str] = mapped_column(String(10), nullable=False)


class BuyerState(Base):
    __tablename__ = "market_buyer_states"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    state: Mapped[str] = mapped_column(String(60), nullable=False)


class TradeRules(Base):
    """One row: lines like 'AFRICA > ASIA' (buyers on the left cannot shop from sellers on the right)."""
    __tablename__ = "market_trade_rules"
    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    text: Mapped[str] = mapped_column(String(4000), default="", nullable=False)


class WholesaleVendor(Base):
    """A China wholesale vendor an admin checked. Only approved sellers can see them."""
    __tablename__ = "market_wholesale_vendors"
    shop_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    min_order: Mapped[int] = mapped_column(nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    checked_until: Mapped[str] = mapped_column(String(10), nullable=False)   # must be re-checked after this day


class VendorApplicant(Base):
    """Signed up on the vendor web page: hidden from everyone until an admin verifies them."""
    __tablename__ = "market_vendor_applicants"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
