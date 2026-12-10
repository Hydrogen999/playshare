import asyncio, os, sys, types, importlib, importlib.abc, importlib.machinery, json
from unittest.mock import MagicMock

# Put this file in backend/tests/ and run it from the backend folder:  python tests/test_calls.py
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

STUB_PREFIXES = ('fastapi', 'sqlalchemy', 'app.database', 'app.models', 'app.security',
                 'app.services.fcm', 'app.services.media', 'app.services.safety',
                 'app.services.userextra', 'app.services.call_log', 'app.config')

class Stub(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if name == 'app.services.ratelimit':
            return None
        if any(name == p or name.startswith(p + '.') for p in STUB_PREFIXES):
            return importlib.machinery.ModuleSpec(name, self, is_package=True)
    def create_module(self, spec):
        m = MagicMock(name=spec.name); m.__path__ = []; m.__spec__ = spec; return m
    def exec_module(self, module): pass

sys.meta_path.insert(0, Stub())
from app.ws import dm
from app.services import ratelimit

# ---------------- fakes ----------------
class FakeWS:
    def __init__(self): self.sent = []; self.dead = False
    async def accept(self): pass
    async def send_text(self, s):
        if self.dead: raise RuntimeError('dead')
        self.sent.append(json.loads(s))
    def types(self): return [m['type'] for m in self.sent]

class FakeLog:
    def __init__(self): self.rows = {}; self.n = 0
    def start(self, a, b, v):
        self.n += 1; i = f'L{self.n}'; self.rows[i] = dict(caller=a, callee=b, status='ringing', answered=False); return i
    def answered(self, i): self.rows[i]['answered'] = True
    def finish(self, i, status):
        r = self.rows[i]
        r['status'] = 'completed' if r['answered'] else status
    def record(self, a, b, v, status): self.n += 1; self.rows[f'L{self.n}'] = dict(caller=a, callee=b, status=status, answered=False)
    def statuses(self): return [r['status'] for r in self.rows.values()]

class FakeFcm:
    on = False
    @staticmethod
    def enabled(): return FakeFcm.on

pushes, ends, missed_dms = [], [], []

def reset(fcm_on=False):
    dm.dm_hub.active_connections.clear(); dm.dm_hub.calls.clear(); dm.dm_hub.pending_calls.clear()
    ratelimit._hits.clear()
    pushes.clear(); ends.clear(); missed_dms.clear()
    dm.call_log = FakeLog(); FakeFcm.on = fcm_on; dm.fcm = FakeFcm
    dm._check = lambda a, t, k: None
    dm._save_missed_call = lambda c, e, t: (missed_dms.append((c, e, t)) or {'type': 'dm:new', 'content': f'Missed {t} call', 'sender_id': c, 'recipient_id': e})
    dm._push_call = lambda c, t, v: pushes.append((c, t, v))
    dm._push_call_end = lambda t: ends.append(t)
    dm.RING_TIMEOUT = 45; dm.RINGING_ACK_WAIT = 5; dm.CALL_RECONNECT_GRACE = 25
    dm.dm_hub._update_last_seen = lambda *a, **k: None
    dm.dm_hub._friend_ids = lambda u: []
    dm.dm_hub._presence_rules = lambda u: (False, False)
    dm.dm_hub._visible_online = lambda u: []

async def online(uid):
    ws = FakeWS(); await dm.dm_hub.connect(uid, ws); return ws

def offer(a, b, video=False): return dm.handle_call(a, {'type': 'call:offer', 'target_id': b, 'offer': {'sdp': 'x'}, 'is_video': video})
def send(a, b, t, **kw): return dm.handle_call(a, {'type': t, 'target_id': b, **kw})

passed = 0
def ok(cond, label):
    global passed
    print(('PASS ' if cond else 'FAIL ') + label)
    if not cond: sys.exit(1)
    passed += 1

# ---------------- scenarios ----------------
async def t_happy():
    reset(); A = await online('A'); B = await online('B')
    await offer('A', 'B')
    ok('call:offer' in B.types(), 'callee receives the offer')
    await send('B', 'A', 'call:ringing')
    ok('call:ringing' in A.types(), 'caller is told it is ringing')
    await send('B', 'A', 'call:answer', answer={'sdp': 'y'})
    ok('call:answer' in A.types(), 'answer reaches caller')
    await send('A', 'B', 'call:ice-candidate', candidate={'c': 1})
    ok('call:ice-candidate' in B.types(), 'ICE flows during the call')
    await send('A', 'B', 'call:end')
    ok('call:end' in B.types(), 'end reaches callee')
    ok(dm.dm_hub.calls == {}, 'call state cleared after end')
    ok(dm.call_log.statuses() == ['completed'], 'answered call logged as completed')
    ok(missed_dms == [], 'no missed-call message for a completed call')

async def t_busy():
    reset(); A = await online('A'); B = await online('B'); C = await online('C')
    await offer('B', 'C'); await send('C', 'B', 'call:answer', answer={})
    await offer('A', 'B')
    unav = [m for m in A.sent if m['type'] == 'call:unavailable']
    ok(unav and unav[0]['reason'] == 'busy', 'caller told the person is busy')
    ok('call:offer' not in [m['type'] for m in B.sent if m.get('sender_id') == 'A'], 'busy person is NOT rung')
    ok('busy' in dm.call_log.statuses(), 'busy attempt logged')
    ok(('A', 'B', 'audio') in missed_dms, 'busy person still gets a missed-call note')
    await offer('B', 'A')
    ok([m for m in B.sent if m['type'] == 'call:unavailable' and m['reason'] == 'You are already on a call.'], 'cannot start a 2nd call while on one')

async def t_ring_timeout():
    reset(); dm.RING_TIMEOUT = 0.2
    A = await online('A'); B = await online('B')
    await offer('A', 'B'); await asyncio.sleep(0.5)
    ok(any(m['type'] == 'call:end' and m.get('is_missed') for m in A.sent), 'caller gets call:end after timeout')
    ok(any(m['type'] == 'call:end' and m.get('is_missed') for m in B.sent), 'callee stops ringing after timeout')
    ok(missed_dms == [('A', 'B', 'audio')], 'missed-call message saved once')
    ok(dm.call_log.statuses() == ['missed'] and dm.dm_hub.calls == {}, 'logged missed, state cleared')

async def t_decline():
    reset(); A = await online('A'); B = await online('B')
    await offer('A', 'B', video=True)
    await send('B', 'A', 'call:reject', call_type='video')
    ok('call:reject' in A.types(), 'caller sees the decline')
    ok(dm.call_log.statuses() == ['declined'] and missed_dms == [('A', 'B', 'video')], 'declined logged + note saved')
    await send('B', 'A', 'call:reject')           # duplicate (lock screen + app)
    ok(len(missed_dms) == 1, 'duplicate decline does not duplicate the note')

async def t_caller_cancels():
    reset(); A = await online('A'); B = await online('B')
    await offer('A', 'B'); await send('A', 'B', 'call:end', is_missed=True, call_type='audio')
    ok('call:end' in B.types() and dm.call_log.statuses() == ['missed'] and len(missed_dms) == 1, 'caller cancel = missed call, callee stops ringing')

async def t_no_ack_push():
    reset(fcm_on=True); dm.RINGING_ACK_WAIT = 0.1
    A = await online('A'); B = await online('B')
    await offer('A', 'B'); await asyncio.sleep(0.3)
    ok(pushes == [('A', 'B', False)], 'no "ringing" ack -> push wake-up sent')
    reset(fcm_on=True); dm.RINGING_ACK_WAIT = 0.1
    A = await online('A'); B = await online('B')
    await offer('A', 'B'); await send('B', 'A', 'call:ringing'); await asyncio.sleep(0.3)
    ok(pushes == [], 'ack received -> no extra push (no double ring)')

async def t_callee_drops_while_ringing():
    reset(fcm_on=True)
    A = await online('A'); B = await online('B')
    await offer('A', 'B'); await send('A', 'B', 'call:ice-candidate', candidate={'n': 1})
    # B's socket dies (phone going to sleep)
    ws = list(dm.dm_hub.active_connections['B'])[0]
    dm.dm_hub.disconnect('B', ws); await asyncio.sleep(0.05)
    ok(('A' in [c for c in [A.types()]] or True) and 'call:end' not in A.types(), 'caller is NOT dropped when callee socket sleeps')
    ok(pushes == [('A', 'B', False)], 'callee woken by push')
    await send('A', 'B', 'call:ice-candidate', candidate={'n': 2})
    B2 = await online('B')
    ok(B2.types().count('call:offer') == 1 and B2.types().count('call:ice-candidate') == 2, 'reconnected phone gets offer + ALL ICE')
    await send('B', 'A', 'call:answer', answer={})
    ok('call:answer' in A.types(), 'call can still be answered after the wake-up')

async def t_caller_drops_while_ringing():
    reset(fcm_on=True)
    A = await online('A'); B = await online('B')
    await offer('A', 'B')
    ws = list(dm.dm_hub.active_connections['A'])[0]
    dm.dm_hub.disconnect('A', ws); await asyncio.sleep(0.05)
    ok(any(m['type'] == 'call:end' for m in B.sent) and dm.dm_hub.calls == {}, 'callee stops ringing if caller vanishes')
    ok(dm.call_log.statuses() == ['missed'], 'logged as missed')

async def t_drop_in_call_grace():
    reset(); dm.CALL_RECONNECT_GRACE = 0.2
    A = await online('A'); B = await online('B')
    await offer('A', 'B'); await send('B', 'A', 'call:answer', answer={})
    ws = list(dm.dm_hub.active_connections['A'])[0]
    dm.dm_hub.disconnect('A', ws)
    A2 = await online('A')                        # signal blip: reconnects within the grace time
    await asyncio.sleep(0.4)
    ok(dm.dm_hub.calls != {} and 'call:end' not in B.types(), 'short signal drop does NOT kill a call in progress')
    ws = list(dm.dm_hub.active_connections['A'])[0]
    dm.dm_hub.disconnect('A', ws); await asyncio.sleep(0.5)
    ok('call:end' in B.types() and dm.dm_hub.calls == {}, 'call ends if the person really is gone')
    ok(dm.call_log.statuses() == ['completed'], 'logged as completed')

async def t_rate_limit():
    reset(); A = await online('A'); B = await online('B')
    for i in range(3):
        await offer('A', 'B'); await send('A', 'B', 'call:end', is_missed=True)
    await offer('A', 'B')
    ok([m for m in A.sent if m['type'] == 'call:unavailable' and 'Too many' in m['reason']], '4th call to the same person in a minute is refused')
    ok(len(dm.dm_hub.calls) == 0, 'refused call does not ring')

async def t_offline_no_push():
    reset(); A = await online('A')
    await offer('A', 'Z')
    ok([m for m in A.sent if m['type'] == 'call:unavailable' and m['reason'] == 'offline'] and dm.call_log.statuses() == ['unavailable'], 'offline + no push = clear message, logged')

async def t_offline_push():
    reset(fcm_on=True); A = await online('A')
    await offer('A', 'Z'); await asyncio.sleep(0.05)
    ok(pushes == [('A', 'Z', False)] and 'Z' in dm.dm_hub.pending_calls, 'offline + push = wake-up sent, offer held')

async def t_blocked():
    reset(); A = await online('A'); B = await online('B')
    dm._check = lambda a, t, k: 'You cannot call this person.'
    await offer('A', 'B')
    ok('call:offer' not in B.types() and dm.dm_hub.calls == {}, 'blocked pair cannot ring')

async def t_third_party():
    reset(); A = await online('A'); B = await online('B'); C = await online('C')
    await offer('A', 'B')
    await send('C', 'B', 'call:answer', answer={}); await send('C', 'A', 'call:end')
    ok('call:answer' not in B.types() and 'call:end' not in A.types() and len(dm.dm_hub.calls) == 1, 'outsiders cannot answer or end someone else\'s call')
    await send('A', 'B', 'call:answer', answer={})
    ok(list(dm.dm_hub.calls.values())[0]['answered_at'] is None, 'caller cannot fake an answer')

async def main():
    for t in [t_happy, t_busy, t_ring_timeout, t_decline, t_caller_cancels, t_no_ack_push,
              t_callee_drops_while_ringing, t_caller_drops_while_ringing, t_drop_in_call_grace,
              t_rate_limit, t_offline_no_push, t_offline_push, t_blocked, t_third_party]:
        print('--', t.__name__); await t()
    print(f'\nALL {passed} CHECKS PASSED')
asyncio.run(main())
