# Put in backend/tests/ and run from the backend folder:  python tests/test_streaks.py
import importlib.util, os, sys
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
spec = importlib.util.spec_from_file_location('streak_rules', os.path.join(ROOT, 'app', 'services', 'streak_rules.py'))
r = importlib.util.module_from_spec(spec); sys.modules['streak_rules'] = r; spec.loader.exec_module(r)

n = 0
def ok(c, label):
    global n
    print(('PASS ' if c else 'FAIL ') + label)
    if not c: sys.exit(1)
    n += 1

A, B = 'alice', 'bob'
def t(day, hour=12, minute=0): return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)
S = r.State

# ---- starting ----
st, o = r.apply_share(S(), A, B, t(1, 10))
ok(o['half_started'] and not o['completed'] and st.half_sender == A and st.count == 0, 'A shares first: the exchange is open, no streak yet')
st, o = r.apply_share(st, B, A, t(1, 18))
ok(o['completed'] and o['started_new'] and st.count == 1 and st.last_day == date(2026, 12, 1) and st.half_sender is None, 'B shares back the same day: streak starts at 1')
ok(r.snapshot(st, A, t(1, 19))['state'] == 'active' and r.snapshot(st, A, t(1, 19))['completed_today'], 'both devices see an active streak, done for today')

# ---- anti-abuse inside one exchange ----
s2, o = r.apply_share(S(), A, B, t(1, 10)); s2, o = r.apply_share(s2, A, B, t(1, 11))
ok(not o['completed'] and not o['half_started'] and s2.half_sender == A and s2.half_at == t(1, 10), 'A sharing twice in a row changes nothing (no self-completion, deadline not extended)')
s3, o = r.apply_share(S(), A, B, t(1, 10)); s3, o = r.apply_share(s3, B, A, t(2, 11))      # 25 h later
ok(not o['completed'] and s3.half_sender == B and s3.count == 0, 'B answering after 24 h does NOT complete it (it becomes B\'s own first half)')
s4, o = r.apply_share(S(), A, B, t(1, 10)); s4, o = r.apply_share(s4, B, A, t(2, 9, 59))   # 23 h 59 m
ok(o['completed'] and s4.count == 1, 'answering at 23 h 59 m still counts')

# ---- days ----
st, o = r.apply_share(st, B, A, t(2, 9)); st, o = r.apply_share(st, A, B, t(2, 10))
ok(o['completed'] and o['incremented'] and st.count == 2 and st.last_day == date(2026, 12, 2), 'next day: second exchange -> 2')
st, o = r.apply_share(st, A, B, t(2, 15)); st, o = r.apply_share(st, B, A, t(2, 16))
ok(o['completed'] and not o['incremented'] and st.count == 2, 'another exchange on the same day does NOT add to the count (no farming)')
st, o = r.apply_share(st, A, B, t(3, 8)); st, o = r.apply_share(st, B, A, t(3, 9))
ok(st.count == 3 and st.best == 3, 'day 3 -> 3, best = 3')

# ---- fairness across midnight ----
m, _ = r.apply_share(st, A, B, t(4, 23, 50)); m, o = r.apply_share(m, B, A, t(5, 0, 10))
ok(o['completed'] and m.count == 4 and m.last_day == date(2026, 12, 4), 'A shares 23:50, B answers 00:10: counted for the day it began (day 4), not lost')
m, _ = r.apply_share(m, A, B, t(5, 9)); m, o = r.apply_share(m, B, A, t(5, 10))
ok(m.count == 5, 'and day 5 still works afterwards')

# ---- evaluate ----
last = date(2026, 12, 10)
ok(r.evaluate(last, 5, date(2026, 12, 10))['state'] == 'active' and not r.evaluate(last, 5, date(2026, 12, 10))['at_risk'], 'same day: active, safe')
e = r.evaluate(last, 5, date(2026, 12, 11))
ok(e['state'] == 'active' and e['at_risk'] and e['expires_at'] == datetime(2026, 12, 12, tzinfo=timezone.utc), 'next day: at risk, deadline = end of that day (UTC)')
e = r.evaluate(last, 5, date(2026, 12, 12))
ok(e['state'] == 'broken' and e['restore_until'] == datetime(2026, 12, 15, tzinfo=timezone.utc), 'a missed day breaks it; restore open for 3 days')
ok(r.evaluate(last, 5, date(2026, 12, 14))['state'] == 'broken' and r.evaluate(last, 5, date(2026, 12, 15))['state'] == 'ended', 'still restorable on the 3rd day; gone on the 4th')
ok(r.evaluate(None, 0, last)['state'] == 'none' and r.evaluate(last, 0, last)['state'] == 'none', 'no streak -> none')
ok(r.evaluate(last, 5, date(2026, 12, 9))['state'] == 'active', 'a device clock set in the past cannot break or extend anything (never negative)')

# ---- restore ----
br = r.State(count=7, best=9, last_day=date(2026, 12, 10))
ok(r.can_restore(br, date(2026, 12, 12)) and not r.can_restore(br, date(2026, 12, 11)) and not r.can_restore(br, date(2026, 12, 15)), 'restore only while broken (not before, not after the 3 days)')
rs = r.apply_restore(br, date(2026, 12, 13))
ok(rs.count == 7 and r.evaluate(rs.last_day, rs.count, date(2026, 12, 13))['state'] == 'active' and r.evaluate(rs.last_day, rs.count, date(2026, 12, 13))['at_risk'], 'restored: same count, active but must complete an exchange TODAY')
try: r.apply_restore(r.State(count=3, last_day=date(2026, 12, 10)), date(2026, 12, 10)); raised = False
except ValueError: raised = True
ok(raised, 'restoring a healthy streak is refused')
rs2, _ = r.apply_share(rs, A, B, t(13, 9)); rs2, o = r.apply_share(rs2, B, A, t(13, 10))
ok(rs2.count == 8, 'after restoring, one exchange today continues the streak (7 -> 8)')
half = r.State(count=7, best=9, last_day=date(2026, 12, 10), half_sender=A, half_at=t(12, 9))
ok(r.apply_restore(half, date(2026, 12, 13)).half_sender is None, 'restore drops a half-finished exchange (it must start after the restore)')

# ---- sharing again while broken / ended = starting over ----
b2, _ = r.apply_share(br, A, B, t(12, 9)); b2, o = r.apply_share(b2, B, A, t(12, 10))
ok(o['started_new'] and b2.count == 1 and b2.best == 9, 'finishing an exchange while broken starts a NEW streak at 1 (old one lost, best score kept)')
en, _ = r.apply_share(br, A, B, t(20, 9)); en, o = r.apply_share(en, B, A, t(20, 10))
ok(o['started_new'] and en.count == 1, 'after the restore window, a new exchange starts at 1')

# ---- what each phone shows ----
w = r.State(count=2, best=2, last_day=date(2026, 12, 1), half_sender=A, half_at=t(2, 9))
sa, sb = r.snapshot(w, A, t(2, 12)), r.snapshot(w, B, t(2, 12))
ok(sa['half']['waiting_on_other'] and not sa['half']['waiting_on_me'] and sb['half']['waiting_on_me'] and not sb['half']['waiting_on_other'], 'A sees "waiting for Bob", Bob sees "your turn" (same server state)')
ok(sa['half']['deadline'] == t(3, 9).isoformat(), 'the countdown deadline is 24 h after the first share, in server time')
ok(r.snapshot(w, B, t(3, 10))['half'] is None, 'an expired first share is no longer shown')
sb2 = r.snapshot(br, A, t(12, 10))
ok(sb2['state'] == 'broken' and sb2['restore_cost'] == r.RESTORE_COST and sb2['count'] == 7, 'broken: shows the old count, the cost and the deadline')
ok(r.snapshot(br, A, t(30, 10))['count'] == 0 and r.snapshot(br, A, t(30, 10))['state'] == 'ended', 'ended: count 0')

# ---- which shares may count ----
ok(r.streak_problem(is_friend=True, reel_already_counted=False) is None, 'friends + new Reel: counts')
ok(r.streak_problem(is_friend=False, reel_already_counted=False) == 'not friends', 'strangers: delivered but never counted')
ok(r.streak_problem(is_friend=True, reel_already_counted=True) is not None, 'the same Reel can only count once for a pair (blocks forwarding it back and forth)')
ok(r.pair_key('b', 'a') == r.pair_key('a', 'b') == ('a:b', 'a', 'b'), 'both directions use one record')

# ---- invariants over a long random run ----
import random
random.seed(7); stt = r.State(); prev_best = 0; now_t = datetime(2026, 1, 1, tzinfo=timezone.utc)
for i in range(4000):
    now_t += timedelta(minutes=random.randint(1, 900))
    who = random.choice([A, B]); stt, o = r.apply_share(stt, who, B if who == A else A, now_t)
    if random.random() < 0.02: stt = r.State(**{**stt.__dict__, 'last_day': stt.last_day - timedelta(days=random.randint(0, 6))}) if stt.last_day else stt
    assert stt.count >= 0 and stt.best >= stt.count and stt.best >= prev_best, (i, stt)
    prev_best = stt.best
ok(True, 'long random run: count never negative, best never goes down')

print(f'\nALL {n} CHECKS PASSED')
