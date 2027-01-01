"""Public store and product pages for sharing on WhatsApp. No phone, bank or ID details."""
import os
from html import escape

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.market import DigitalFile, GiftProduct, Product, Shop
from app.models.user import User
from app.routers.market_digital import features
from app.routers.market_promos import active_deals
from app.services import market_billing as billing
from app.services import market_trust as trust

router = APIRouter(tags=["market share"])


def _visible(db: Session, shop: Shop | None) -> bool:
    if not shop or shop.status != "approved" or shop.id in billing.overdue_shop_ids(db):
        return False
    owner = db.get(User, shop.owner_id)
    return bool(owner) and not owner.is_banned


def _products(db: Session, shop_id: str, only: str = "") -> list:
    on = features(db)
    q = db.query(Product).filter(Product.shop_id == shop_id)
    if not on.digital:
        q = q.filter(Product.id.notin_(db.query(DigitalFile.product_id)))
    if not on.gifts:
        q = q.filter(Product.id.notin_(db.query(GiftProduct.product_id)))
    if only:
        q = q.filter(Product.id == only)
    return q.order_by(Product.created_at.desc()).limit(30).all()


def _page(request: Request, title: str, text: str, image: str, body: str, status: int = 200,
          link: str = "") -> HTMLResponse:
    base = str(request.base_url).rstrip("/")
    if request.url.hostname not in ("localhost", "127.0.0.1"):
        base = base.replace("http://", "https://")
    og = f'<meta property="og:image" content="{escape(base + image)}">' if image else ""
    return HTMLResponse(status_code=status, content=f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>
<meta property="og:title" content="{escape(title)}"><meta property="og:description" content="{escape(text[:160])}">{og}
<style>body{{font-family:system-ui,sans-serif;max-width:560px;margin:auto;padding:16px;color-scheme:light dark}}
img{{width:100%;border-radius:12px}}.warn{{color:#c45500;font-weight:700}}</style></head>
<body>{body}{f'<p><a href="zuno://join/{escape(link)}"><b>Open in Zuno</b></a></p>' if link else ''}
<p>To buy, you need the Zuno Chat app.</p></body></html>""")


def _gone(request: Request) -> HTMLResponse:
    return _page(request, "Not available", "", "", "<h1>This is not available right now.</h1>", 404)


def _item(p: Product, deals: dict) -> str:
    price = deals[p.id].sale_price if p.id in deals else p.price
    return f'<img src="{escape(p.image_url)}" alt=""><h2>{escape(p.name)}</h2><p>\u20a6{price:,}</p>'


def _warning(db: Session, shop_id: str) -> str:
    return f'<p class="warn">{trust.NOTICE}</p>' if shop_id in trust.held_ids(db) else ""


@router.get("/store/{shop_id}", response_class=HTMLResponse)
def store_page(shop_id: str, request: Request, db: Session = Depends(get_db)):
    s = db.get(Shop, shop_id)
    if not _visible(db, s):
        return _gone(request)
    items, deals = _products(db, s.id), active_deals(db)
    body = (f"<h1>{escape(s.name)}</h1><p>{escape(s.state)}</p>{_warning(db, s.id)}<p>{escape(s.about)}</p>"
            + "".join(_item(p, deals) for p in items))
    return _page(request, s.name, s.about, items[0].image_url if items else "", body, link=f"store/{s.id}")


@router.get("/item/{product_id}", response_class=HTMLResponse)
def item_page(product_id: str, request: Request, db: Session = Depends(get_db)):
    p = db.get(Product, product_id)
    s = db.get(Shop, p.shop_id) if p else None
    if not _visible(db, s) or not _products(db, s.id, p.id):
        return _gone(request)
    body = (f"{_warning(db, s.id)}{_item(p, active_deals(db))}<p>{escape(p.description)}</p>"
            f'<p>Sold by <a href="/store/{escape(s.id)}">{escape(s.name)}</a></p>')
    return _page(request, p.name, p.description or s.name, p.image_url, body, link=f"item/{p.id}")


@router.get("/.well-known/assetlinks.json")
def asset_links():
    """Lets Android open our links in the app. ANDROID_SHA256 holds the signing fingerprints, comma separated."""
    prints = [x.strip().upper() for x in os.environ.get("ANDROID_SHA256", "").split(",") if x.strip()]
    return [{"relation": ["delegate_permission/common.handle_all_urls"],
             "target": {"namespace": "android_app", "package_name": "com.zuno87a64",
                        "sha256_cert_fingerprints": prints}}] if prints else []
