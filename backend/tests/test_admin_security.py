# Put in backend/tests/ and run from the backend folder:  python tests/test_admin_security.py
import importlib.util, os, sys, time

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

# ================= TOTP =================
t = load('totp', 'app/services/totp.py')
rfc = b'12345678901234567890'                                  # RFC 6238 test secret
ok(t.code_for_step(rfc, 59 // 30, digits=8) == '94287082', 'RFC 6238 test vector T=59 -> 94287082 (matches Google Authenticator maths)')
ok(t.code_for_step(rfc, 1111111109 // 30, digits=8) == '07081804', 'RFC 6238 test vector T=1111111109 -> 07081804')
ok(t.code_for_step(rfc, 20000000000 // 30, digits=8) == '65353130', 'RFC 6238 test vector T=20000000000 -> 65353130')
sec = t.derive_secret('k' * 40, 'user-1', 1)
ok(len(sec) == 20 and sec == t.derive_secret('k' * 40, 'user-1', 1), 'secret is derived (same every time, 20 bytes) - nothing needs storing')
ok(sec != t.derive_secret('k' * 40, 'user-2', 1) and sec != t.derive_secret('k' * 40, 'user-1', 2) and sec != t.derive_secret('j' * 40, 'user-1', 1), 'different admin / version / server key -> different secret')
now = 1_700_000_000
good = t.code_for_step(sec, t.current_step(now))
ok(t.verify(sec, good, now=now) == t.current_step(now), 'the current code is accepted')
ok(t.verify(sec, t.code_for_step(sec, t.current_step(now) - 1), now=now) is not None, 'the previous 30-second code is accepted (clock drift)')
ok(t.verify(sec, t.code_for_step(sec, t.current_step(now) + 5), now=now) is None, 'a code from the future is refused')
ok(t.verify(sec, t.code_for_step(sec, t.current_step(now) - 5), now=now) is None, 'an old code is refused')
step = t.verify(sec, good, now=now)
ok(t.verify(sec, good, now=now, last_used_step=step) is None, 'the same code cannot be used twice (replay protection)')
ok(t.verify(sec, ' ' + good[:3] + ' ' + good[3:] + ' ', now=now) == step, 'spaces typed into the code are ignored')
ok(t.verify(sec, '12345', now=now) is None and t.verify(sec, '', now=now) is None and t.verify(sec, None, now=now) is None and t.verify(sec, 'abcdef', now=now) is None, 'wrong length / empty / letters are refused')
uri = t.otpauth_uri(sec, 'admin@zuno.com')
ok(uri.startswith('otpauth://totp/Zuno%20Admin:admin%40zuno.com?secret=') and 'period=30' in uri and 'digits=6' in uri, 'authenticator-app link is well formed')
codes = t.new_recovery_codes()
ok(len(codes) == 8 and len(set(codes)) == 8 and all(len(c) == 9 and c[4] == '-' for c in codes), '8 different recovery codes like xxxx-xxxx')
hashes = [t.hash_recovery('k' * 40, 'u1', c) for c in codes]
ok(all(c not in ''.join(hashes) for c in codes), 'only hashes are stored, never the codes')
left = t.use_recovery('k' * 40, 'u1', codes[3].upper().replace('-', ' '), hashes)
ok(left is not None and len(left) == 7 and t.hash_recovery('k' * 40, 'u1', codes[3]) not in left, 'a recovery code works (case/spacing forgiving) and is then spent')
ok(t.use_recovery('k' * 40, 'u1', codes[3], left) is None, 'a spent recovery code cannot be used again')
ok(t.use_recovery('k' * 40, 'u2', codes[0], hashes) is None and t.use_recovery('k' * 40, 'u1', 'zzzz-zzzz', hashes) is None, "another admin's code / a made-up code is refused")

# ================= roles =================
r = load('admin_rbac', 'app/services/admin_rbac.py')
ok(r.perms_for('super_admin') == set(r.PERMS), 'super admin can do everything')
ok(not r.has_perm('admin', 'admins.manage') and not r.has_perm('admin', 'coins.grant') and not r.has_perm('admin', 'sessions.manage_all'), 'a normal administrator cannot manage admins, give coins, or end other admins\' sessions')
ok(r.has_perm('admin', 'users.ban') and r.has_perm('admin', 'verification.decide') and r.has_perm('admin', 'users.read_sensitive'), 'administrator can ban, decide verification, and see IPs')
ok(r.has_perm('moderator', 'reports.resolve') and r.has_perm('moderator', 'users.ban') and not r.has_perm('moderator', 'users.read_sensitive') and not r.has_perm('moderator', 'verification.decide'), 'moderator handles reports and bans but sees no email/IP and decides no verification')
ok(r.has_perm('support', 'users.read') and not r.has_perm('support', 'users.ban') and not r.has_perm('support', 'users.read_sensitive') and not r.has_perm('support', 'verification.decide'), 'support staff are read-only without private data')
ok(r.perms_for('analyst') == {'overview.read', 'sessions.own'}, 'analyst sees totals only, no personal data')
ok(r.perms_for('hacker') == set() and not r.has_perm('', 'users.read') and not r.has_perm(None, 'users.read'), 'unknown or empty role has no permissions')
ok(all(p in r.PERMS for role in r.MATRIX.values() for p in role), 'no role grants a permission that does not exist (typo guard)')
ok(r.mask_email('jane.doe@gmail.com') == 'j*******@gmail.com' and r.mask_email('a@b.co') == 'a**@b.co' and r.mask_email('nonsense') == '***', 'email masking')
own = ['boss']
ok(r.resolve_role(None, 'boss', True, own) == 'super_admin', 'owner listed in ADMIN_USERNAMES is super admin')
ok(r.resolve_role(None, 'helper', True, own) == 'admin', 'another old-style admin becomes a normal administrator (not super)')
ok(r.resolve_role('moderator', 'boss', True, own) == 'moderator', 'an explicit role wins')
ok(r.resolve_role('super_admin', 'x', False, own) is None and r.resolve_role(None, 'boss', False, own) is None, 'a non-admin account never gets a dashboard role, whatever a role row says')
ok(r.resolve_role('made-up', 'x', True, own) == 'admin', 'a corrupted role value falls back to the safe normal-admin role')

print(f'\nALL {n} CHECKS PASSED')
