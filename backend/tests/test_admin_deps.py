# Put in backend/tests/ and run from the backend folder:  python tests/test_admin_deps.py
# Runs the REAL admin_auth.py and admin_deps.py with a pretend database and web framework.
import importlib.util, json, os, sys, types
from datetime import datetime, timedelta, timezone

import jwt

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
KEY = 'k' * 48

n = 0
def ok(c, label):
    global n
    print(('PASS ' if c else 'FAIL ') + label)
    if not c: sys.exit(1)
    n += 1

# ---------------- pretend modules ----------------
def mod(name, **attrs):
    m = types.ModuleType(name); m.__dict__.update(attrs); sys.modules[name] = m; return m
class HTTPException(Exception):
    def __init__(self, status_code, detail=None): self.status_code, self.detail = status_code, detail
class Creds:
    def __init__(self, c): self.credentials = c
mod('fastapi', Depends=lambda f=None: f, HTTPException=HTTPException, Request=object)
mod('fastapi.security', HTTPAuthorizationCredentials=Creds, HTTPBearer=lambda **k: object())
mod('sqlalchemy'); mod('sqlalchemy.orm', Session=object)
settings = types.SimpleNamespace(SECRET_KEY=KEY, ADMIN_APP_TOKEN_ACCESS=True, admin_usernames=['boss'])
mod('app'); mod('app.models'); mod('app.services')
mod('app.config', settings=settings)
mod('app.database', get_db=lambda: None)

class Row:
    def __init__(self, **kw): self.__dict__.update(kw)
class AdminSession(Row): pass
class AdminRole(Row): pass
class AdminMfa(Row): pass
class SecurityEvent(Row): pass
class User(Row): pass
mod('app.models.admin_security', AdminSession=AdminSession, AdminRole=AdminRole, AdminMfa=AdminMfa, SecurityEvent=SecurityEvent)
mod('app.models.user', User=User)
def decode_token(t): return jwt.decode(t, KEY, algorithms=['HS256'], options={"require": ["exp", "sub"]})
mod('app.security', decode_token=decode_token)
mod('app.services.ip_log', pick_ip=lambda f, c: c or '0.0.0.0')
revoked_users = set()
mod('app.services.token_guard', token_ok=lambda db, uid, iat: uid not in revoked_users)

def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    m = importlib.util.module_from_spec(spec); sys.modules[name] = m; spec.loader.exec_module(m); return m
totp = load('app.services.totp', 'app/services/totp.py'); sys.modules['app.services'].totp = totp
load('app.services.admin_rbac', 'app/services/admin_rbac.py')
aa = load('app.services.admin_auth', 'app/services/admin_auth.py'); sys.modules['app.services'].admin_auth = aa
deps = load('app.services.admin_deps', 'app/services/admin_deps.py')

class FakeDB:
    def __init__(self): self.store = {}; self.events = []; self.commits = 0
    def put(self, cls, key, obj): self.store[(cls, key)] = obj; return obj
    def get(self, cls, key): return self.store.get((cls, key))
    def add(self, o):
        if isinstance(o, SecurityEvent): self.events.append(o)
        else: self.store[(type(o), getattr(o, 'id', None) or getattr(o, 'user_id', None))] = o
    def commit(self): self.commits += 1
    def rollback(self): pass

now = datetime.now(timezone.utc)
def world():
    db = FakeDB()
    db.put(User, 'boss1', User(id='boss1', username='boss', email='b@x.com', role='admin', is_banned=False))
    db.put(User, 'mod1', User(id='mod1', username='mod', email='m@x.com', role='admin', is_banned=False))
    db.put(AdminRole, 'mod1', AdminRole(user_id='mod1', role='moderator'))
    db.put(User, 'plain1', User(id='plain1', username='plain', email='p@x.com', role='user', is_banned=False))
    return db
def new_session(db, uid, **kw):
    s = AdminSession(id='s-' + uid, user_id=uid, created_at=now, last_seen_at=kw.get('last_seen', now), expires_at=kw.get('expires', now + timedelta(hours=8)),
                     mfa_at=kw.get('mfa_at', now), ip='1.1.1.1', user_agent='t', revoked_at=kw.get('revoked'), revoked_reason='')
    db.put(AdminSession, s.id, s); return s, aa.make_session_token(s.id, uid, s.expires_at)
req = types.SimpleNamespace(headers={}, client=types.SimpleNamespace(host='9.9.9.9'), method='GET', url=types.SimpleNamespace(path='/api/v1/admin/x'))
def call(perm, token, db, **kw):
    dep = deps.require_perm(perm, **kw)
    return dep(req, Creds(token) if token else None, db)
def status_of(fn):
    try: fn(); return 200, None
    except HTTPException as e: return e.status_code, e.detail

# ---------------- pure rules ----------------
ok(aa.session_problem(None, now + timedelta(hours=1), now, now) is None, 'a normal session is fine')
ok(aa.session_problem(now, now + timedelta(hours=1), now, now) and 'ended' in aa.session_problem(now, now + timedelta(hours=1), now, now), 'a revoked session is refused')
ok('expired' in aa.session_problem(None, now - timedelta(seconds=1), now, now), 'a session past its 8-hour limit is refused')
ok('inactivity' in aa.session_problem(None, now + timedelta(hours=1), now - timedelta(minutes=31), now), 'a session idle for 31 minutes is refused')
ok(aa.session_problem(None, now + timedelta(hours=1), now - timedelta(minutes=29), now) is None, 'a session idle for 29 minutes is still fine')
ok(aa.mfa_is_fresh(now - timedelta(minutes=9), now) and not aa.mfa_is_fresh(now - timedelta(minutes=11), now) and not aa.mfa_is_fresh(None, now), '2FA counts as fresh for 10 minutes only')
naive = datetime.utcnow() - timedelta(minutes=2)
ok(aa.mfa_is_fresh(naive, now), 'a database timestamp without timezone is handled')

# ---------------- tokens are kept apart ----------------
s_boss, admin_tok = None, None
db = world(); s_boss, admin_tok = new_session(db, 'boss1')
user_tok = jwt.encode({"sub": "boss1", "exp": now + timedelta(hours=1), "iat": now}, KEY, algorithm='HS256')
try: jwt.decode(admin_tok, KEY, algorithms=['HS256']); passed = True
except jwt.PyJWTError: passed = False
ok(not passed, 'a dashboard token is useless as a normal app login (other key and audience)')
try: aa.decode_session_token(user_tok); passed = True
except jwt.PyJWTError: passed = False
ok(not passed, 'a normal app login token is useless as a dashboard session')
try: aa.decode_session_token(aa.make_ticket('boss1')); passed = True
except jwt.PyJWTError: passed = False
ok(not passed, 'the 2FA-setup ticket cannot be used as a session')
ok(aa.decode_ticket(aa.make_ticket('boss1'))['sub'] == 'boss1', 'the setup ticket works for setup')
expired = jwt.encode({"sub": "boss1", "aud": "admin-enroll", "exp": now - timedelta(minutes=1)}, aa._signing_key(), algorithm='HS256')
try: aa.decode_ticket(expired); passed = True
except jwt.PyJWTError: passed = False
ok(not passed, 'an expired setup ticket is refused')

# ---------------- the permission gate ----------------
ctx = call('users.read_sensitive', admin_tok, db)
ok(ctx.user.username == 'boss' and ctx.role == 'super_admin' and ctx.session is not None, 'owner signs in as super admin with a real session')
ok(status_of(lambda: call('users.read', None, db)) == (401, 'Not authenticated'), 'no token -> 401')
ok(status_of(lambda: call('users.read', 'garbage', db))[0] == 401, 'garbage token -> 401')
ok(status_of(lambda: call('users.read', user_tok, db))[0] == 401, 'a normal app login cannot open admin routes')

# moderator: right role, wrong power
db = world(); _, mod_tok = new_session(db, 'mod1')
ok(call('users.ban', mod_tok, db).role == 'moderator', 'moderator may ban')
code, detail = status_of(lambda: call('users.read_sensitive', mod_tok, db))
ok(code == 403 and any(e.kind == 'forbidden' and 'users.read_sensitive' in e.detail for e in db.events), 'moderator asking for private data -> 403 and the attempt is logged')
ok(status_of(lambda: call('admins.manage', mod_tok, db))[0] == 403, 'moderator cannot manage admins')

# plain user with a forged session row
db = world(); _, tok = new_session(db, 'plain1')
ok(status_of(lambda: call('overview.read', tok, db))[0] == 401, 'a non-admin cannot use a session even if one exists (and it gets revoked)')
ok(db.get(AdminSession, 's-plain1').revoked_at is not None, '...and the session is ended')

# session life cycle
db = world(); s, tok = new_session(db, 'boss1', revoked=now)
ok(status_of(lambda: call('overview.read', tok, db))[0] == 401, 'revoked session -> 401 immediately')
db = world(); s, tok = new_session(db, 'boss1', last_seen=now - timedelta(minutes=45))
ok(status_of(lambda: call('overview.read', tok, db))[0] == 401, 'idle session -> 401')
db = world(); s, tok = new_session(db, 'boss1', last_seen=now - timedelta(minutes=5))
call('overview.read', tok, db)
ok((aa._now() - aa.aware(s.last_seen_at)).total_seconds() < 5, 'activity refreshes the idle timer')
db = world(); s, tok = new_session(db, 'boss1'); db.get(User, 'boss1').is_banned = True
ok(status_of(lambda: call('overview.read', tok, db))[0] == 401, 'banning an admin kills their session')
db = world(); s, tok = new_session(db, 'mod1'); db.get(User, 'mod1').role = 'user'
ok(status_of(lambda: call('overview.read', tok, db))[0] == 401, 'removing admin rights kills their session')
db = world(); s, tok = new_session(db, 'boss1'); s.user_id = 'someone-else'
ok(status_of(lambda: call('overview.read', tok, db))[0] == 401, 'a token whose session belongs to another person is refused')

# sensitive actions need a fresh 2FA code
db = world(); s, tok = new_session(db, 'boss1', mfa_at=now - timedelta(minutes=30))
ok(status_of(lambda: call('users.ban', tok, db, fresh=True)) == (403, 'mfa_required'), 'old 2FA + sensitive action -> asked for a new code')
s.mfa_at = now
ok(status_of(lambda: call('users.ban', tok, db, fresh=True))[0] == 200, 'fresh 2FA + sensitive action -> allowed')
ok(status_of(lambda: call('users.read', tok, db))[0] == 200, 'plain reading never needs a fresh code')

# the Flutter app's own admin screen (normal login) - verification only
db = world()
ok(call('verification.read', user_tok, db, allow_app_token=True).session is None, "the app's verification screen still works with the normal login")
ok(status_of(lambda: call('users.read', user_tok, db))[0] == 401, '...but the same login cannot open any other admin route')
ok(status_of(lambda: call('verification.decide', user_tok, db, allow_app_token=True, fresh=True))[0] == 200, 'the app screen can decide verification (it has no 2FA prompt)')
settings.ADMIN_APP_TOKEN_ACCESS = False
ok(status_of(lambda: call('verification.read', user_tok, db, allow_app_token=True))[0] == 401, 'with ADMIN_APP_TOKEN_ACCESS=False the app screen is switched off')
settings.ADMIN_APP_TOKEN_ACCESS = True
plain_tok = jwt.encode({"sub": "plain1", "exp": now + timedelta(hours=1), "iat": now}, KEY, algorithm='HS256')
ok(status_of(lambda: call('verification.read', plain_tok, db, allow_app_token=True))[0] == 403, 'a normal user through the app route -> 403')
revoked_users.add('boss1')
ok(status_of(lambda: call('verification.read', user_tok, db, allow_app_token=True))[0] == 401, 'a signed-out-everywhere normal login stops working here too')
revoked_users.clear()

# ---------------- second factor + recovery (real totp, pretend database) ----------------
db = world(); mfa = AdminMfa(user_id='boss1', enabled=True, version=1, last_step=0, recovery_json='[]')
sec = aa.secret_for(mfa); step = totp.current_step(); code = totp.code_for_step(sec, step)
ok(aa.check_second_factor(db, mfa, code) == 'totp' and mfa.last_step == step, 'a correct 2FA code passes and is remembered')
ok(aa.check_second_factor(db, mfa, code) is None, 'the same code is refused the second time')
codes = totp.new_recovery_codes(); mfa.recovery_json = json.dumps([totp.hash_recovery(KEY, 'boss1', c) for c in codes])
ok(aa.check_second_factor(db, mfa, codes[0]) == 'recovery' and len(json.loads(mfa.recovery_json)) == 7, 'a recovery code passes once and is spent')
ok(aa.check_second_factor(db, mfa, codes[0]) is None, 'a spent recovery code is refused')
mfa.recovery_json = 'not json'
ok(aa.check_second_factor(db, mfa, 'abcd-efgh') is None, 'damaged recovery data never crashes a login')
mfa.version = 2
ok(aa.secret_for(mfa) != sec and aa.check_second_factor(db, mfa, totp.code_for_step(sec, totp.current_step() + 1)) is None, 'after a 2FA reset (version +1) the old authenticator stops working')

# ---------------- admin password rule ----------------
rb = sys.modules['app.services.admin_rbac']
ok(rb.admin_password_problem('Short1!') and rb.admin_password_problem('alllowercaseletters') and rb.admin_password_problem('Password12345!') and rb.admin_password_problem('aaaaaaaaaaaa1A!') , 'weak admin passwords are refused (short / one character type / common word / repeated)')
ok(rb.admin_password_problem('Tr1cky-Horse-Battery') is None, 'a long mixed password is accepted')

print(f'\nALL {n} CHECKS PASSED')
