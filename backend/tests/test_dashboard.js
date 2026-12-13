// Run from the backend folder:  node tests/test_dashboard.js   (needs Node.js; checks the admin page code)
const fs = require('fs'), vm = require('vm');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', '..', 'frontend', 'admin.html'), 'utf8');
let code = html.match(/<script>([\s\S]*)<\/script>/)[1];
code += '\n;globalThis.__t = { esc, ago, flag, viewOverview, userRows, drawerUser, viewVerification, drawerApp, viewReports, viewActivity, donut, chartBars, viewSecurity, viewSessions, viewTeam, enrollPanel, codesPanel, stepModal, can, allowedPages, api, askStepUp, submitStepUp, signOut, setMe: (m) => { me = m; token = "tok"; } };';
const cache = {}; const mk = () => new Proxy({ classList: { add() {}, remove() {}, toggle() {} }, style: {}, dataset: {}, addEventListener() {}, setSelectionRange() {}, focus() {} }, { get: (t, k) => (k in t ? t[k] : ''), set: (t, k, v) => ((t[k] = v), true) });
const ctx = { console, setTimeout, clearTimeout, Date, Math, Number, String, JSON, Promise, URL, Error, Proxy, Object, Array,
  sessionStorage: { getItem: () => '', setItem() {}, removeItem() {} },
  document: { getElementById: (id) => (cache[id] = cache[id] || mk()), addEventListener() {}, activeElement: null, querySelector: mk },
  window: { open() {} }, fetch: (...a) => ctx.__fetch(...a), __fetch: async () => ({ ok: false, status: 401, json: async () => ({}) }), confirm: () => true, location: {} };
ctx.globalThis = ctx; vm.createContext(ctx);
let n = 0; const ok = (c, l) => { console.log((c ? 'PASS ' : 'FAIL ') + l); if (!c) process.exit(1); n++; };
vm.runInContext(code, ctx);
const T = ctx.__t;
ok(true, 'dashboard script loads without errors');
const ALL = ['overview.read','users.read','users.read_sensitive','users.ban','reports.read','reports.resolve','verification.read','verification.decide','security.read','audit.read','ads.manage','coins.grant','admins.manage','sessions.manage_all','sessions.own'];
T.setMe({ username: 'boss', role: 'super_admin', role_label: 'Super admin', perms: ALL });

const X = '<img src=x onerror=alert(1)>', Q = '"><script>alert(2)</script>';
ok(T.esc(X) === '&lt;img src=x onerror=alert(1)&gt;' && T.esc(Q).indexOf('<') < 0, 'esc() neutralises tags and quotes');
ok(T.flag('NG') === '\u{1F1F3}\u{1F1EC}' && T.flag('') === '\u{1F30D}' && T.flag('zzz') === '\u{1F30D}', 'flag(): NG -> flag, empty/odd -> globe');
ok(T.ago(null) === 'never' && T.ago(new Date().toISOString()) === 'just now', 'ago() works');

const user = { id: 'u1', username: X, email: Q, role: 'user', country: 'NG', country_name: 'Nigeria', created_at: new Date().toISOString(), last_seen: null,
  is_premium: true, is_verified: false, is_banned: false, ip: Q, ip_at: null, open_reports: 2, level: 3, coins: 50 };
const rows = T.userRows([user]);
ok(rows.indexOf('<img') < 0 && rows.indexOf('<script') < 0 && rows.includes('&lt;img'), 'users table: hostile username/email/IP are escaped');
ok(rows.includes('Nigeria') && rows.includes('PREMIUM') && rows.includes('2 open'), 'users table shows country, premium and open reports');
ok(T.userRows([]).includes('No users found'), 'empty users list message');

const detail = Object.assign({}, user, { bio: X, premium_plan: 'monthly', premium_expires_at: null, verification_status: 'under_review', reports_filed: 1, distinct_ips: 2,
  ip_history: [{ ip: Q, forwarded: X, user_agent: X, event: 'login', at: new Date().toISOString() }],
  reports: [{ id: 'r', reason: X, details: Q, status: 'open', target_type: 'user', reporter: X, at: new Date().toISOString() }] });
const dr = T.drawerUser(detail);
ok(dr.indexOf('<img') < 0 && dr.indexOf('<script') < 0, 'user drawer: bio, IP history, user-agent, reports are escaped');
ok(dr.includes('data-ban="u1"') && !dr.includes('data-unban'), 'active user shows a Ban button');
ok(T.drawerUser(Object.assign({}, detail, { is_banned: true })).includes('data-unban="u1"'), 'banned user shows an Unban button');
ok(!T.drawerUser(Object.assign({}, detail, { role: 'admin' })).includes('data-ban='), 'an admin cannot be banned from the dashboard');

const app = { id: 'a1', status: 'under_review', full_name: X, username: X, category: Q, reason: X, website: Q, social_links: [X, { a: 1 }], notes: X, payment_status: 'paid',
  payment: { provider: X, status: 'paid', amount_cents: 5000, currency: 'USD' }, documents: [{ id: 'd1', name: X, mime: 'image/png', size: 2048 }], reviews: [{ decision: X, reason: Q, at: new Date().toISOString() }], rejection_reason: X };
const da = T.drawerApp(app);
ok(da.indexOf('<img') < 0 && da.indexOf('<script') < 0, 'verification drawer: all applicant text is escaped');
ok(da.includes('data-act="approve"') && da.includes('data-act="reject"') && da.includes('data-act="request-info"') && !da.includes('data-act="revoke"'), 'under review -> approve / reject / ask for info');
ok(T.drawerApp(Object.assign({}, app, { status: 'approved' })).includes('data-act="revoke"'), 'approved -> remove badge');
ok(!T.drawerApp(Object.assign({}, app, { status: 'rejected' })).includes('data-act='), 'rejected -> no actions offered (server would refuse)');
ok(T.viewVerification([{ id: 'a', username: X, full_name: X, category: Q, status: 'under_review', payment_status: 'paid', created_at: new Date().toISOString() }], 'under_review').indexOf('<img') < 0, 'verification list is escaped');

const rep = T.viewReports([{ id: 'u', username: X, country: 'GH', country_name: 'Ghana', reports: 3, is_banned: false, last_report: new Date().toISOString() }],
  [{ id: 'r1', target_type: 'user', reason: X, details: Q, reporter: X, reported: X, reported_user_id: 'u', created_at: new Date().toISOString() }]);
ok(rep.indexOf('<img') < 0 && rep.indexOf('<script') < 0 && rep.includes('data-rres="ban"'), 'reports page is escaped and offers dismiss / handled / ban');
ok(T.viewReports([], []).includes('No open reports'), 'empty reports message');

const series = Array.from({ length: 14 }, (_, i) => ({ date: '2026-12-' + String(i + 1).padStart(2, '0'), count: i }));
const ov = T.viewOverview({ users: { total: 120, premium: 30, free: 90, verified: 5, banned: 2, online_now: 9 }, queues: { pending_verification: 4, open_reports: 7, reported_accounts: 3 },
  signups: { today: 6, last_7_days: 40, series }, countries: [{ code: 'NG', name: 'Nigeria', count: 80 }, { code: '', name: X, count: 3 }] });
ok(ov.includes('Premium users') && ov.includes('Free users') && ov.includes('Banned accounts') && ov.includes('Verification requests') && ov.indexOf('<img') < 0, 'overview shows premium, free, banned, verification queue; escaped');
ok(T.donut(0, 0).includes('0%') && T.donut(30, 90).includes('25%'), 'donut handles zero and 25%');
ok(T.viewActivity([{ action: 'ban', admin: X, target: Q, details: X, at: new Date().toISOString() }]).indexOf('<img') < 0, 'activity log is escaped');

// ---------------- permissions in the page (the server is the real gate; this only hides buttons) ----------------
const asRole = (perms) => T.setMe({ username: 'x', role: 'r', role_label: 'R', perms });
asRole(['overview.read', 'sessions.own']);
ok(T.allowedPages().map((p) => p[0]).join() === 'overview,sessions', 'analyst menu: only Overview and Sessions');
asRole(['users.read', 'verification.read', 'sessions.own']);
ok(!T.drawerUser(detail).includes('data-ban='), 'support staff do not see the Ban button');
ok(!T.drawerApp(app).includes('data-act='), 'without "decide" permission the verification buttons are hidden');
ok(!T.viewReports([], [{ id: 'r1', target_type: 'user', reason: 'x', reporter: 'a', reported: 'b', reported_user_id: 'u', created_at: new Date().toISOString() }]).includes('data-rres='), 'without "resolve" permission the report buttons are hidden');
asRole(['reports.read', 'reports.resolve', 'users.ban', 'sessions.own']);
const rr = T.viewReports([], [{ id: 'r1', target_type: 'user', reason: 'x', reporter: 'a', reported: 'b', reported_user_id: 'u', created_at: new Date().toISOString() }]);
ok(rr.includes('data-rres="dismiss"') && rr.includes('data-rres="ban"'), 'moderator sees dismiss / handled / ban');
T.setMe({ username: 'boss', role: 'super_admin', role_label: 'Super admin', perms: ALL });
ok(T.allowedPages().length === 9, 'super admin sees all 9 pages');

// ---------------- new pages are escaped ----------------
const sec = T.viewSecurity([{ kind: 'login_fail', email: X, ip: Q, user_agent: X, detail: Q, at: new Date().toISOString() }, { kind: 'unknown_kind', email: '', ip: '', detail: '', user_agent: '', at: null }]);
ok(sec.indexOf('<img') < 0 && sec.indexOf('<script') < 0 && sec.includes('Failed sign-in'), 'security log: hostile text is escaped, event names are readable');
const ses = T.viewSessions([{ id: 's1', user: X, ip: Q, user_agent: X, created_at: new Date().toISOString(), last_seen_at: new Date().toISOString(), current: false }, { id: 's2', user: 'me', ip: '1.1.1.1', user_agent: '', created_at: null, last_seen_at: null, current: true }], true);
ok(ses.indexOf('<img') < 0 && ses.includes('data-revoke="s1"') && !ses.includes('data-revoke="s2"') && ses.includes('THIS SESSION'), 'sessions: you cannot end your own current session by mistake; other sessions can be ended');
const team = T.viewTeam({ roles: [{ key: 'admin', label: 'Administrator' }, { key: 'super_admin', label: 'Super admin' }], admins: [{ id: 'a1', username: X, email: Q, role: 'admin', mfa_enabled: false, last_login: null, is_you: false }, { id: 'a2', username: 'boss', email: 'b@x.com', role: 'super_admin', mfa_enabled: true, last_login: new Date().toISOString(), is_you: true }] });
ok(team.indexOf('<img') < 0 && team.indexOf('<script') < 0 && team.includes('2FA NOT SET UP') && team.includes('data-removeadmin="a1"') && !team.includes('data-removeadmin="a2"') && team.includes('data-resetmfa="a2"'), 'team page: escaped, shows who has no 2FA, you cannot remove yourself');
ok(!team.includes('<option value="super_admin">') || team.indexOf('id="newRole"') > 0 && !team.slice(team.indexOf('id="newRole"')).includes('value="super_admin"'), 'the "add admin" form does not offer super admin');
const en = T.enrollPanel({ secret: 'ABCDEFGHIJKLMNOP', otpauth_uri: 'otpauth://totp/Zuno:a@b.c?secret=ABCDEFGHIJKLMNOP' });
ok(en.includes('ABCD EFGH IJKL MNOP') && en.includes('href="otpauth://totp/'), '2FA setup shows the key in groups of 4 and an authenticator link');
ok(!T.enrollPanel({ secret: 'AAAA', otpauth_uri: 'javascript:alert(1)' }).includes('javascript:'), 'a non-otpauth link is never rendered');
ok(T.enrollPanel({ secret: X, otpauth_uri: '' }).indexOf('<img') < 0, 'setup panel escapes its input');
const cp = T.codesPanel(['abcd-efgh', X]);
ok(cp.includes('abcd-efgh') && cp.indexOf('<img') < 0 && cp.includes('data-downloadcodes'), 'recovery codes panel is escaped and has a download button');
ok(T.stepModal('Wrong <b>code</b>').includes('&lt;b&gt;') && T.stepModal('').includes('data-stepok'), 'the 2FA confirmation pop-up escapes messages');

// ---------------- sign-in plumbing with a pretend server ----------------
(async () => {
  const calls = [];
  const resp = (status, body) => ({ ok: status < 400, status, json: async () => body });
  // 1) sensitive action: server says "mfa_required" -> pop-up -> step-up succeeds -> action retried once
  const script = [resp(403, { detail: 'mfa_required' }), resp(200, { ok: true }), resp(200, { ok: true })];
  ctx.__fetch = async (url, o) => { calls.push(url + ' ' + (o && o.method)); return script.shift(); };
  const p = T.api('/admin/users/u1/ban', { method: 'POST', body: { reason: 'x' } });
  await new Promise((r) => setTimeout(r, 20));
  ok(ctx.document.getElementById('stepLayer').innerHTML.includes('Confirm with your 2FA code'), 'a sensitive action opens the 2FA confirmation pop-up');
  ctx.document.getElementById('stepCodeInput').value = '123456';
  await T.submitStepUp();
  const out = await p;
  ok(out.ok === true && calls.length === 3 && calls[1].includes('/admin/auth/step-up') && calls[2].includes('/admin/users/u1/ban'), 'after a good code the action is retried automatically (ban -> step-up -> ban)');
  // 2) wrong code keeps the pop-up open with the server message
  calls.length = 0;
  const script2 = [resp(403, { detail: 'mfa_required' }), resp(401, { detail: 'That code is not right. Wait for the next code in your app and try again.' })];
  ctx.__fetch = async () => script2.shift();
  const p2 = T.api('/admin/users/u1/ban', { method: 'POST' }); p2.catch(() => {});
  await new Promise((r) => setTimeout(r, 20));
  ctx.document.getElementById('stepCodeInput').value = '000000';
  await T.submitStepUp();
  ok(ctx.document.getElementById('stepErr').textContent.includes('not right') && ctx.document.getElementById('stepLayer').innerHTML.includes('Confirm'), 'a wrong 2FA code shows the message and keeps the pop-up open (user is NOT signed out)');
  // 3) a lost session signs out with the server message
  ctx.__fetch = async () => resp(401, { detail: 'Your session was ended. Please sign in again.' });
  let err = null; try { await T.api('/admin/overview'); } catch (e) { err = e; }
  ok(err && err.status === 401 && ctx.document.getElementById('loginErr').textContent.includes('session was ended'), 'a revoked session signs the dashboard out immediately and tells the admin why');
  // 4) normal failures show the server message
  T.setMe({ username: 'boss', role: 'super_admin', role_label: 'Super admin', perms: ALL });
  ctx.__fetch = async () => resp(403, { detail: "You don't have permission to do that." });
  err = null; try { await T.api('/admin/team'); } catch (e) { err = e; }
  ok(err && err.status === 403 && err.message.includes("permission"), 'a 403 shows the permission message');
  console.log('\nALL ' + n + ' CHECKS PASSED');
})().catch((e) => { console.log('FAIL (exception): ' + e.stack); process.exit(1); });

