"""Digital products and shop gift cards. The buyer still pays the seller directly."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.market import DigitalFile, Features, GiftProduct, Order, OrderItem, Product
from app.models.safety import MediaFile
from app.models.user import User
from app.routers.market_promos import _shop
from app.services.admin_deps import AdminContext, require_perm
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1", tags=["market digital"])

MAX_FILE = 20 * 1024 * 1024
TYPES = {b"%PDF": "pdf", b"PK\x03\x04": "zip", b"\x89PNG": "png", b"\xff\xd8\xff": "jpg"}
PAID = ("confirmed", "shipped", "received", "disputed")


def features(db: Session) -> Features:
    row = db.get(Features, 1)
    if not row:
        row = Features(id=1, digital=False, gifts=False)
        db.add(row)
        db.commit()
    return row


def _photo(db: Session, me: User, url: str) -> str:
    f = db.get(MediaFile, url.removeprefix("/media/").split(".")[0])
    if not url.startswith("/media/") or not f or f.owner_id != me.id or not f.mime.startswith("image/"):
        raise HTTPException(400, "Upload a cover photo first.")
    return url


@router.get("/market/features")
def get_features(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    f = features(db)
    return {"digital": f.digital, "gifts": f.gifts}


@router.post("/market/digital")
async def add_digital(request: Request, file: UploadFile = File(...), name: str = Form(..., min_length=3, max_length=80),
                      price: int = Form(..., gt=0, le=1_000_000_000), image_url: str = Form(...),
                      description: str = Form("", max_length=1000),
                      me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketfile", 10, 3600, me.id)
    if not features(db).digital:
        raise HTTPException(403, "Digital products are not available yet.")
    s = _shop(db, me)
    data = await file.read(MAX_FILE + 1)
    if not data or len(data) > MAX_FILE:
        raise HTTPException(413, "The file is empty or larger than 20 MB.")
    ext = next((e for head, e in TYPES.items() if data.startswith(head)), None)
    if not ext:
        raise HTTPException(415, "Only PDF, ZIP, PNG or JPG files can be sold.")
    p = Product(shop_id=s.id, name=name.strip(), price=price, category="other",
                image_url=_photo(db, me, image_url), description=description.strip())
    db.add(p)
    db.flush()
    db.add(DigitalFile(product_id=p.id, ext=ext, data=data))
    db.commit()
    return {"ok": True}


class GiftIn(BaseModel):
    value: int = Field(ge=500, le=1_000_000)
    image_url: str


@router.post("/market/gift-cards")
def add_gift(data: GiftIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not features(db).gifts:
        raise HTTPException(403, "Gift cards are not available yet.")
    s = _shop(db, me)
    p = Product(shop_id=s.id, name=f"Gift card {data.value:,}", price=data.value, category="other",
                image_url=_photo(db, me, data.image_url),
                description=f"Spend it only at {s.name}. The seller receives your money, not Zuno.")
    db.add(p)
    db.flush()
    db.add(GiftProduct(product_id=p.id, value=data.value))
    db.commit()
    return {"ok": True}


@router.get("/market/orders/{order_id}/file")
def download(order_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    item = db.get(OrderItem, order_id)
    f = db.get(DigitalFile, item.product_id) if item else None
    if not o or o.buyer_id != me.id or o.status not in PAID or not f:
        raise HTTPException(404, "The file is available after the seller confirms your payment.")
    return Response(content=f.data, media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="download.{f.ext}"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


class FeaturesIn(BaseModel):
    digital: bool
    gifts: bool


@router.get("/admin/market/features")
def admin_get(ctx: AdminContext = Depends(require_perm("verification.read")), db: Session = Depends(get_db)):
    f = features(db)
    return {"digital": f.digital, "gifts": f.gifts}


@router.post("/admin/market/features")
def admin_set(data: FeaturesIn, ctx: AdminContext = Depends(require_perm("settings.write", fresh=True)),
              db: Session = Depends(get_db)):
    f = features(db)
    f.digital, f.gifts = data.digital, data.gifts
    db.commit()
    return {"ok": True}
