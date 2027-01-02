"""Who can see and buy from which shop."""
from __future__ import annotations

from datetime import date, timedelta

from app.models.market import CountryLock, Shop, TradeRules, VendorApplicant, WholesaleVendor
from app.models.user import User
from app.services import market_trust as trust

AFRICA = set("DZ AO BJ BW BF BI CV CM CF TD KM CG CD CI DJ EG GQ ER SZ ET GA GM GH GN GW KE LS LR LY MG MW ML MR MU MA MZ "
             "NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW".split())
ASIA = set("AF AM AZ BH BD BT BN KH CN GE HK IN ID IR IQ IL JP JO KZ KW KG LA LB MO MY MV MN MM NP KP OM PK PS PH QA SA "
           "SG KR LK SY TW TJ TH TL TR TM AE UZ VN YE".split())
REGIONS = {"AFRICA": AFRICA, "ASIA": ASIA}
DEFAULT = ""


def lock_country(db, user_id: str, detected: str) -> None:
    """Called on each signed-in request. A change of country is accepted at most once in 30 days."""
    if len(detected) != 2:
        return
    lock = db.get(CountryLock, user_id)
    if lock and (lock.country == detected or lock.changed_on > (date.today() - timedelta(days=30)).isoformat()):
        return
    user = db.get(User, user_id)
    if not user or not user.profile:
        return
    if lock:
        lock.country, lock.changed_on = detected, date.today().isoformat()
    else:
        db.add(CountryLock(user_id=user_id, country=detected, changed_on=date.today().isoformat()))
    user.profile.country = detected
    db.commit()


def rules_text(db) -> str:
    row = db.get(TradeRules, "main")
    return row.text if row else DEFAULT


def parse(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.upper().splitlines():
        if not line.strip():
            continue
        parts = [x.strip() for x in line.split(">")]
        if len(parts) != 2 or not all(x in REGIONS or (len(x) == 2 and x.isalpha()) for x in parts):
            raise ValueError(f"Cannot read this line: {line[:40]}")
        out.append((parts[0], parts[1]))
    return out


def blocked(db, buyer: str, seller: str) -> bool:
    hit = lambda code, key: code in REGIONS.get(key, {key})
    return buyer != seller and any(hit(buyer, a) and hit(seller, b) for a, b in parse(rules_text(db)))


def is_seller(db, user_id: str) -> bool:
    """An approved shop that is not itself a wholesale vendor."""
    vendors = {i for (i,) in db.query(WholesaleVendor.shop_id)}
    return any(i not in vendors for (i,) in db.query(Shop.id).filter(Shop.owner_id == user_id, Shop.status == "approved"))


def can_see(db, buyer: str, shop: Shop, user_id: str, held=None) -> bool:
    """Vendors: sellers only. Same country: always. Abroad: green-badge shops that no rule blocks."""
    vendor = db.get(WholesaleVendor, shop.id)
    if vendor:
        return vendor.checked_until >= date.today().isoformat() and is_seller(db, user_id)
    if db.get(VendorApplicant, shop.owner_id):
        return False
    if buyer and shop.country == buyer:
        return True
    if blocked(db, buyer, shop.country):
        return False
    return bool(trust.summary(db, shop.id, trust.held_ids(db) if held is None else held)["verified"])


def hidden_shop_ids(db, user_id: str, buyer: str) -> list[str]:
    held = trust.held_ids(db)
    vendors = db.query(WholesaleVendor.shop_id)
    rows = db.query(Shop).filter(Shop.status == "approved", Shop.owner_id != user_id,
                                 (Shop.country != buyer) | Shop.id.in_(vendors) | Shop.owner_id.in_(db.query(VendorApplicant.user_id))).all()
    return [s.id for s in rows if not can_see(db, buyer, s, user_id, held)]
