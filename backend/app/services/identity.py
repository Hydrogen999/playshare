"""Legal name and phone. The phone is NOT proven to be theirs until SMS codes are added."""
import re
import unicodedata

from app.models.identity import Identity

_P = """234NG 233GH 254KE 256UG 255TZ 27ZA 237CM 225CI 221SN 250RW 232SL 251ET 20EG 212MA 213DZ 216TN 260ZM 263ZW
1US 44GB 33FR 49DE 39IT 34ES 31NL 353IE 91IN 92PK 880BD 86CN 81JP 82KR 62ID 60MY 63PH 65SG 66TH 84VN 90TR
971AE 966SA 974QA 965KW 968OM 973BH 962JO 961LB 964IQ 55BR 52MX 61AU 64NZ"""
PREFIXES = {p[:-2]: p[-2:] for p in _P.split()}       # +1 is shared by the US and Canada


def clean(db, real_name, phone, user_id=None):
    """Returns (name, phone, country) or raises ValueError with a message for the user."""
    name = " ".join(str(real_name or "").split())
    if len(name.split()) < 2 or len(name) > 120 or any(c.isdigit() for c in name):
        raise ValueError("Enter your real first and last name, as on your bank account.")
    number = re.sub(r"[\s()-]", "", str(phone or ""))
    if not re.fullmatch(r"\+[1-9]\d{7,14}", number):
        raise ValueError("Enter your phone number with the country code, for example +2348012345678.")
    other = db.query(Identity).filter(Identity.phone == number).first()
    if other and other.user_id != user_id:
        raise ValueError("That phone number is already on another account.")
    country = next((PREFIXES[number[1:n]] for n in (4, 3, 2) if number[1:n] in PREFIXES), "")
    return name, number, country


def save(db, user, real_name, phone, request):
    if db.get(Identity, user.id):
        raise ValueError("Your details are already saved. Contact support to change them.")
    name, number, country = clean(db, real_name, phone, user.id)
    ip = request.headers.get("cf-ipcountry", "").upper()[:2]
    db.add(Identity(user_id=user.id, real_name=name, phone=number, phone_country=country, ip_country=ip))
    if country and country == ip and user.profile:     # phone and connection agree
        user.profile.country = country
    db.commit()


def _words(text):
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return set(re.findall(r"[a-z]{2,}", plain))


def payout_problem(db, user_id, account_name):
    i = db.get(Identity, user_id)
    if not i:
        return "Add your real name and phone number at /identity before withdrawing."
    if len(_words(i.real_name) & _words(account_name)) < 2:
        return "The payout account name does not match the name on your Zuno account."
    return None
