# Put in backend/tests/ and run from the backend folder:  python tests/test_admin_helpers.py
import importlib.util, os, sys, types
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

# ---------------- admin_stats ----------------
st = load('admin_stats', 'app/services/admin_stats.py')
now = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
stamps = [now, now - timedelta(hours=2), now - timedelta(days=1), now - timedelta(days=3), now - timedelta(days=40), None,
          datetime(2026, 12, 12, 9, 0)]                      # last one is "naive" (SQLite style)
s = st.day_series(stamps, 14, now)
ok(len(s) == 14 and s[-1]['date'] == '2026-12-12' and s[0]['date'] == '2026-11-29', 'chart covers exactly the last 14 days, oldest first')
ok(s[-1]['count'] == 3, "today counts 3 (including a timestamp without timezone)")
ok(s[-2]['count'] == 1 and s[-4]['count'] == 1 and s[-3]['count'] == 0, 'quiet days appear as 0 (no gaps)')
ok(sum(d['count'] for d in s) == 5, 'accounts older than 14 days and empty values are ignored')
ok(st.clamp_paging(0, 5000) == (1, 100) and st.clamp_paging('x', None) == (1, 25) and st.clamp_paging(3, 10) == (3, 10), 'paging is always safe (page>=1, limit<=100)')
ok(st.like_pattern('  jo%hn_\\ ') == '%john%' and st.like_pattern('') is None and st.like_pattern('%%') is None, 'search text cannot add its own wildcards')
ok(len(st.like_pattern('a' * 500)) <= 66, 'very long search text is cut')
ok(st.iso(None) is None and st.iso(datetime(2026, 1, 1)).endswith('+00:00'), 'dates always carry a timezone')

# ---------------- ip_log ----------------
rows = []
class FakeEvent:
    def __init__(self, **kw): self.kw = kw
class FakeSession:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def add(self, e): rows.append(e.kw)
    def commit(self): pass
    def query(self, *a): return MagicMock()
fake_db = types.ModuleType('app.database'); fake_db.SessionLocal = lambda: FakeSession()
fake_models = types.ModuleType('app.models.admin_log'); fake_models.LoginEvent = FakeEvent
for name, mod in (('app', types.ModuleType('app')), ('app.models', types.ModuleType('app.models')),
                  ('app.database', fake_db), ('app.models.admin_log', fake_models)):
    sys.modules.setdefault(name, mod)
sys.modules['app.database'] = fake_db; sys.modules['app.models.admin_log'] = fake_models
ip = load('ip_log', 'app/services/ip_log.py')

ok(ip.pick_ip('41.58.1.9, 10.0.0.2', '10.0.0.2') == '41.58.1.9', 'uses the visitor address from the proxy header')
ok(ip.pick_ip('', '102.89.3.4') == '102.89.3.4', 'no header -> uses the direct connection')
ok(ip.pick_ip('<script>alert(1)</script>', '102.89.3.4') == '102.89.3.4', 'junk in the header is ignored (cannot inject text into the dashboard)')
ok(ip.pick_ip('2001:db8::1', None) == '2001:db8::1' and ip.pick_ip(None, None) == 'unknown', 'IPv6 works; nothing known -> "unknown"')

ip.record('u1', '41.58.1.9', '10.0.0.2', 'Mozilla/5.0', 'login')
ip.record('u1', '41.58.1.9', '10.0.0.2', 'Mozilla/5.0', 'login')
ok(len(rows) == 1 and rows[0]['ip'] == '41.58.1.9' and rows[0]['event'] == 'login', 'the same person + address is saved once, not on every reconnect')
ip.record('u1', '41.58.1.77', '10.0.0.2', 'Mozilla/5.0', 'login')
ip.record('u1', '41.58.1.9', '10.0.0.2', 'Mozilla/5.0', 'connect')
ok(len(rows) == 3, 'a NEW address (or a different kind of event) is saved')
ip.record('u2', 'x' * 400, '1.2.3.4', 'U' * 900, 'login')
ok(len(rows[-1]['forwarded']) <= 255 and len(rows[-1]['user_agent']) <= 255, 'stored text is length-limited')
class Boom:
    def __enter__(self): raise RuntimeError('db down')
    def __exit__(self, *a): return False
ip.SessionLocal = lambda: Boom()
ip.record('u3', '9.9.9.9', None, None, 'login')
ok(True, 'a database failure while logging never breaks login (error is swallowed)')

print(f'\nALL {n} CHECKS PASSED')
