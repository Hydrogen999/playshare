# Put in backend/tests/ and run from the backend folder:  python tests/test_security.py
import asyncio, importlib.util, json, os, sys, time, types
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

n = 0
def ok(c, label):
    global n
    print(('PASS ' if c else 'FAIL ') + label)
    if not c: sys.exit(1)
    n += 1

# ================= payment checks =================
pc = load('payment_checks', 'app/services/payment_checks.py')
chk = pc.check_payment
good_paystack = {"amount": 70000, "currency": "NGN", "reference": "ref1", "status": "success"}
ok(chk(good_paystack, expected_amount_minor=70000, expected_currency="NGN", reference="ref1") is None, 'Paystack: exact payment is accepted')
ok(chk({**good_paystack, "amount": 69999}, expected_amount_minor=70000, expected_currency="NGN", reference="ref1") == "Amount mismatch", 'Paystack: even 1 kobo too little is refused')
ok(chk({**good_paystack, "currency": "GHS"}, expected_amount_minor=70000, expected_currency="NGN", reference="ref1") == "Currency mismatch", 'paying the same number in a cheaper currency is refused')
ok(chk({**good_paystack, "reference": "someone-elses"}, expected_amount_minor=70000, expected_currency="NGN", reference="ref1") == "Reference mismatch", "another transaction's record cannot be used for this order")
ok(chk({"amount": 70000}, expected_amount_minor=70000, expected_currency="NGN", reference="ref1") is None, 'fields the provider leaves out are skipped (no false refusals)')
ok(chk({"amount": 5.0, "currency": "USD", "tx_ref": "flw_1"}, expected_amount_minor=500, expected_currency="USD", reference="flw_1", amount_in_major_units=True) is None, 'Flutterwave: $5.00 for a $5 pack is accepted')
ok(chk({"amount": 4.99, "currency": "USD", "tx_ref": "flw_1"}, expected_amount_minor=500, expected_currency="USD", reference="flw_1", amount_in_major_units=True) == "Amount mismatch", 'Flutterwave: $4.99 for a $5 pack is refused')
ok(chk({"amount": 5.0, "currency": "NGN", "tx_ref": "flw_1"}, expected_amount_minor=500, expected_currency="USD", reference="flw_1", amount_in_major_units=True) == "Currency mismatch", 'Flutterwave: 5 naira for a 5 dollar pack is refused')
ok(chk({"amount": "abc"}, expected_amount_minor=1, expected_currency="USD", reference="r") == "Amount missing" and chk({}, expected_amount_minor=1, expected_currency="USD", reference="r") == "Amount mismatch", 'garbage or missing amount never passes')
ok(chk({"amount": 7000000}, expected_amount_minor=70000, expected_currency="NGN", reference="r") is None, 'paying more than asked is fine')

# ================= HTTP security =================
hs = load('http_security', 'app/services/http_security.py')
weak = hs.secret_key_problem
ok(weak("dev-secret-change-me-in-production-please", "postgresql://x") is not None, 'real server + default secret key -> refuses to start')
ok(weak("short", "postgresql://x") is not None, 'real server + short secret key -> refuses to start')
ok(weak("a" * 48, "postgresql://x") is None, 'real server + long random key -> starts')
ok(weak("dev-secret-change-me-in-production-please", "sqlite:///./playsphere.db") is None, 'local test database + default key -> allowed')
ok(hs.max_body_bytes("application/json") == hs.MB and hs.max_body_bytes("multipart/form-data; boundary=x") == 40 * hs.MB, 'JSON bodies capped at 1 MB, uploads at 40 MB')
ok(dict(hs.extra_headers(False)).get(b"x-content-type-options") == b"nosniff" and b"strict-transport-security" not in dict(hs.extra_headers(False)) and b"strict-transport-security" in dict(hs.extra_headers(True)), 'headers: nosniff always, HSTS only on HTTPS')

async def run_asgi(method, headers, app_headers=None, scheme="http"):
    sent = []
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": app_headers or [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})
    mw = hs.SecurityMiddleware(inner)
    async def send(m): sent.append(m)
    async def receive(): return {"type": "http.request", "body": b""}
    await mw({"type": "http", "method": method, "headers": headers, "scheme": scheme}, receive, send)
    return sent
r = asyncio.run(run_asgi("GET", []))
hdrs = dict(r[0]["headers"])
ok(r[0]["status"] == 200 and hdrs[b"x-content-type-options"] == b"nosniff" and hdrs[b"referrer-policy"] == b"no-referrer", 'normal response gets the safe headers')
r = asyncio.run(run_asgi("GET", [(b"x-forwarded-proto", b"https")]))
ok(b"strict-transport-security" in dict(r[0]["headers"]), 'HTTPS (as seen behind the proxy) gets HSTS')
r = asyncio.run(run_asgi("GET", [], app_headers=[(b"x-frame-options", b"DENY")]))
ok([v for k, v in r[0]["headers"] if k == b"x-frame-options"] == [b"DENY"], 'a header the route already set is not overwritten (admin page keeps DENY)')
r = asyncio.run(run_asgi("POST", [(b"content-type", b"application/json"), (b"content-length", str(5 * hs.MB).encode())]))
ok(r[0]["status"] == 413 and json.loads(r[1]["body"])["detail"], 'a 5 MB JSON body is refused with 413 before the app sees it')
r = asyncio.run(run_asgi("POST", [(b"content-type", b"multipart/form-data; boundary=a"), (b"content-length", str(30 * hs.MB).encode())]))
ok(r[0]["status"] == 200, 'a 30 MB video upload still goes through')
r = asyncio.run(run_asgi("POST", [(b"content-type", b"multipart/form-data; boundary=a"), (b"content-length", str(80 * hs.MB).encode())]))
ok(r[0]["status"] == 413, 'an 80 MB upload is refused')
r = asyncio.run(run_asgi("POST", [(b"content-length", b"not-a-number")]))
ok(r[0]["status"] == 200, 'a garbage Content-Length header does not crash the server')
sent = []
async def ws_app(scope, receive, send): sent.append(scope["type"])
asyncio.run(hs.SecurityMiddleware(ws_app)({"type": "websocket", "headers": []}, None, None))
ok(sent == ["websocket"], 'WebSocket connections pass straight through')

# ================= token revocation =================
class Row:  # stands in for the database row
    def __init__(self, ts): self.tokens_valid_after = ts
class FakeDB:
    def __init__(self): self.row = None; self.added = []; self.commits = 0
    def get(self, model, uid): return self.row
    def add(self, r): self.added.append(r); self.row = r
    def commit(self): self.commits += 1
fake_models = types.ModuleType('app.models.security_state')
class UserSecurity:
    def __init__(self, user_id): self.user_id = user_id; self.tokens_valid_after = None
fake_models.UserSecurity = UserSecurity
for name in ('app', 'app.models'):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules['app.models.security_state'] = fake_models
sqla = types.ModuleType('sqlalchemy'); sqla_orm = types.ModuleType('sqlalchemy.orm'); sqla_orm.Session = object
sys.modules.setdefault('sqlalchemy', sqla); sys.modules['sqlalchemy.orm'] = sqla_orm
tg = load('token_guard', 'app/services/token_guard.py')
db = FakeDB(); now = int(time.time())
ok(tg.token_ok(db, 'u1', now - 1000) is True, 'no revocation yet -> every token works (also old tokens without iat)')
ok(tg.token_ok(db, 'u1', None) is True, 'no revocation + token without a timestamp -> still works (existing logins are not broken by the update)')
tg.revoke_all(db, 'u1')
ok(db.commits == 1 and db.row.tokens_valid_after is not None, 'revoke_all saves the moment of revocation')
ok(tg.token_ok(db, 'u1', now - 3600) is False, 'a token issued BEFORE the revocation is refused (stolen token dies)')
ok(tg.token_ok(db, 'u1', None) is False, 'a token with no timestamp is refused after a revocation')
ok(tg.token_ok(db, 'u1', int(time.time()) + 1) is True, 'a fresh login AFTER the revocation works')
ok(tg.token_ok(db, 'u1', 'junk') is False, 'a garbage timestamp is refused')
db2 = FakeDB(); db2.row = Row(datetime.now(timezone.utc) - timedelta(hours=1)); tg._cache.clear()
ok(tg.token_ok(db2, 'u2', int(time.time()) - 7200) is False and tg.token_ok(db2, 'u2', int(time.time())) is True, 'older tokens refused, newer accepted (existing revocation read from the database)')
db3 = FakeDB(); db3.row = Row(datetime.utcnow() - timedelta(hours=1)); tg._cache.clear()   # naive timestamp (SQLite style)
ok(tg.token_ok(db3, 'u3', int(time.time())) is True, 'a timestamp without timezone is handled')

# ================= JWT rules (only if PyJWT is installed) =================
try:
    import jwt
    secret = 'k' * 40
    good = jwt.encode({"sub": "u", "exp": datetime.now(timezone.utc) + timedelta(hours=1), "iat": datetime.now(timezone.utc)}, secret, algorithm="HS256")
    noexp = jwt.encode({"sub": "u"}, secret, algorithm="HS256")
    nosub = jwt.encode({"exp": datetime.now(timezone.utc) + timedelta(hours=1)}, secret, algorithm="HS256")
    opts = dict(algorithms=["HS256"], options={"require": ["exp", "sub"]}, leeway=10)
    ok(jwt.decode(good, secret, **opts)["sub"] == "u", 'a normal token decodes')
    for label, tok in (('without expiry', noexp), ('without a user', nosub)):
        try: jwt.decode(tok, secret, **opts); passed = True
        except jwt.PyJWTError: passed = False
        ok(not passed, f'a token {label} is refused')
    try: jwt.decode(jwt.encode({"sub": "u", "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, 'x' * 40, algorithm="HS256"), secret, **opts); passed = True
    except jwt.PyJWTError: passed = False
    ok(not passed, 'a token signed with a different key is refused')
    try: jwt.decode(jwt.encode({"sub": "u", "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, secret, algorithm="none") if False else jwt.encode({"sub": "u", "exp": 9999999999}, None, algorithm="none"), secret, **opts); passed = True
    except jwt.PyJWTError: passed = False
    ok(not passed, 'an unsigned ("alg: none") token is refused')
except ImportError:
    print('SKIP JWT checks (PyJWT not installed here)')

print(f'\nALL {n} CHECKS PASSED')
