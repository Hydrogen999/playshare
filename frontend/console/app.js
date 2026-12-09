'use strict';
// Every piece of text from the server is inserted with textContent, never as HTML.
const root = document.getElementById('root');
let token = sessionStorage.getItem('ct') || '';
let adminEmail = sessionStorage.getItem('ce') || '';
let tab = 'overview';
let counts = {};

function el(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of kids.flat()) if (c != null) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
const money = c => (c < 0 ? '-' : '') + '$' + (Math.abs(c) / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const num = n => Number(n || 0).toLocaleString();
const when = s => (s ? new Date(s).toLocaleString() : '-');
const pill = s => el('span', { class: 'pill ' + s, text: String(s).replace(/_/g, ' ') });

async function api(path, method = 'GET', body) {
  const r = await fetch('/console-api' + path, {
    method,
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) { logout(); throw new Error('Session ended. Sign in again.'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || 'Something went wrong');
  return data;
}

function logout() { token = ''; sessionStorage.clear(); renderLogin(); }

function ask(title, withReason = true) {
  return new Promise(res => {
    const ta = el('textarea', { rows: '3', placeholder: 'Reason (the person will see it)' });
    const m = el('div', { class: 'modal' }, el('div', { class: 'box' }, el('h1', { text: title }), withReason ? ta : null,
      el('div', { class: 'bar' },
        el('button', { class: 'btn', text: 'Confirm', onclick: () => { if (withReason && ta.value.trim().length < 3) return; m.remove(); res(ta.value.trim()); } }),
        el('button', { class: 'btn ghost', text: 'Cancel', onclick: () => { m.remove(); res(null); } }))));
    document.body.append(m);
  });
}
function modal(...content) {
  const m = el('div', { class: 'modal', onclick: e => { if (e.target === m) m.remove(); } },
    el('div', { class: 'box' }, ...content, el('div', { class: 'bar' }, el('button', { class: 'btn ghost', text: 'Close', onclick: () => m.remove() }))));
  document.body.append(m);
  return m;
}
async function act(fn) { try { await fn(); await show(tab); await refreshCounts(); } catch (e) { alert(e.message); } }

// ------------------------------------------------------------ login
function renderLogin() {
  const email = el('input', { type: 'email', placeholder: 'Email', autocomplete: 'username' });
  const pw = el('input', { type: 'password', placeholder: 'Password', autocomplete: 'current-password' });
  const code = el('input', { inputmode: 'numeric', maxlength: '6', placeholder: '6-digit code from your authenticator app' });
  const err = el('div', { class: 'err' });
  const go = async () => {
    err.textContent = '';
    try {
      const r = await fetch('/console-api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.value, password: pw.value, code: code.value }) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || 'Sign in failed');
      token = d.token; adminEmail = d.email;
      sessionStorage.setItem('ct', token); sessionStorage.setItem('ce', adminEmail);
      renderApp();
    } catch (e) { err.textContent = e.message; }
  };
  code.addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
  root.replaceChildren(el('div', { class: 'login' }, el('div', { class: 'box' },
    el('h1', { text: 'Admin console' }), el('p', { text: 'Authorised staff only.' }), email, pw, code, err,
    el('button', { class: 'btn', text: 'Sign in', onclick: go }))));
}

// ------------------------------------------------------------- shell
const TABS = [['overview', 'Overview'], ['ads', 'Ads', 'ads_pending'], ['verification', 'Verification', 'verification_pending'],
  ['reports', 'Reports', 'reports_open'], ['users', 'Users'], ['refunds', 'Refunds', 'refunds_due'], ['audit', 'Audit log']];

function renderApp() {
  const nav = el('nav', {}, el('h2', { text: 'Console' }),
    TABS.map(([id, label, key]) => el('button', { id: 'nav-' + id, class: id === tab ? 'on' : '', onclick: () => show(id) },
      el('span', { text: label }), el('span', { class: 'badge', id: 'b-' + id, style: 'display:none' }))),
    el('button', { onclick: logout }, el('span', { text: 'Sign out (' + adminEmail + ')' })));
  root.replaceChildren(el('div', { class: 'app' }, nav, el('main', { id: 'main' })));
  show(tab); refreshCounts();
}
async function refreshCounts() {
  try {
    counts = (await api('/overview')).queues;
    for (const [id, , key] of TABS) {
      const b = document.getElementById('b-' + id);
      if (b && key) { b.textContent = counts[key] || 0; b.style.display = counts[key] ? '' : 'none'; }
    }
  } catch (e) { /* ignore */ }
}
async function show(id) {
  tab = id;
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.id === 'nav-' + id));
  const main = document.getElementById('main');
  main.replaceChildren(el('p', { text: 'Loading…' }));
  try { main.replaceChildren(await VIEWS[id]()); } catch (e) { main.replaceChildren(el('p', { class: 'err', text: e.message })); }
}
const card = (l, v, s) => el('div', { class: 'card' }, el('div', { class: 'l', text: l }), el('div', { class: 'v', text: v }), s ? el('div', { class: 's', text: s }) : null);

// ---------------------------------------------------------- overview
async function overview() {
  const d = await api('/overview'), u = d.users, r = d.revenue_cents;
  const max = Math.max(1, ...d.revenue_series.map(x => x.cents));
  const W = 720, H = 140, bw = W / d.revenue_series.length;
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg'); svg.setAttribute('viewBox', `0 0 ${W} ${H + 18}`); svg.style.width = '100%';
  d.revenue_series.forEach((p, i) => {
    const h = Math.max(2, (Math.max(p.cents, 0) / max) * H);
    const rect = document.createElementNS(NS, 'rect');
    rect.setAttribute('x', i * bw + 2); rect.setAttribute('y', H - h); rect.setAttribute('width', bw - 4); rect.setAttribute('height', h);
    rect.setAttribute('rx', 3); rect.setAttribute('fill', p.cents > 0 ? '#7c5cff' : '#262d42');
    const t = document.createElementNS(NS, 'title'); t.textContent = p.date + ': ' + money(p.cents); rect.append(t); svg.append(rect);
  });
  const src = r.month_by_source;
  return el('div', {}, el('h3', { text: 'Overview' }),
    el('div', { class: 'grid' }, card('Revenue today', money(r.today)), card('Last 7 days', money(r.last_7d)),
      card('This month', money(r.this_month), 'premium ' + money(src.premium) + ' · ads ' + money(src.ads) + ' · verification ' + money(src.verification) + ' · refunds ' + money(src.refund)),
      card('All time', money(r.all_time))),
    el('div', { class: 'card', style: 'margin-bottom:18px' }, el('div', { class: 'l', text: 'Revenue, last 30 days (USD)' }), svg),
    el('div', { class: 'grid' }, card('Total users', num(u.total), '+' + num(u.new_today) + ' today · +' + num(u.new_7d) + ' this week · +' + num(u.new_30d) + ' this month'),
      card('Active in 24h', num(u.active_24h)), card('Active in 7 days', num(u.active_7d)), card('Active in 30 days', num(u.active_30d)),
      card('Inactive (30+ days)', num(u.inactive)), card('Banned accounts', num(u.banned)),
      card('Premium users', num(u.premium)), card('Free users', num(u.free)), card('Verified accounts', num(u.verified))),
    el('div', { class: 'grid' }, card('Ads live', num(d.ads.live)), card('Ad views (all time)', num(d.ads.impressions)), card('Ad clicks (all time)', num(d.ads.clicks)),
      card('Waiting for approval', num(counts.ads_pending || d.queues.ads_pending) + ' ads · ' + num(d.queues.verification_pending) + ' verifications')));
}

// --------------------------------------------------------------- ads
async function ads() {
  const sel = el('select', {}, ...[['pending_review', 'Waiting for approval'], ['live', 'Live'], ['rejected', 'Rejected'], ['ended', 'Ended'], ['awaiting_payment', 'Unpaid'], ['', 'All']].map(([v, t]) => el('option', { value: v, text: t })));
  sel.value = window.__adsFilter ?? 'pending_review';
  sel.onchange = () => { window.__adsFilter = sel.value; show('ads'); };
  const rows = await api('/ads?status=' + encodeURIComponent(sel.value));
  const body = rows.map(a => el('tr', {},
    el('td', {}, el('b', { text: a.business_name }), el('div', { class: 's', text: a.title })),
    el('td', { text: a.advertiser + ' (' + a.advertiser_email + ')' }),
    el('td', { text: a.package + ' · ' + a.price_label + (a.countries.length ? ' · ' + a.countries.join(', ') : ' · worldwide') }),
    el('td', {}, pill(a.status), a.refund_state === 'due' ? el('div', { class: 'pill bad', text: 'refund due' }) : null, a.review_note ? el('div', { class: 's', text: a.review_note }) : null),
    el('td', { text: num(a.impressions) + ' views · ' + num(a.clicks) + ' clicks' }),
    el('td', {},
      el('button', { class: 'btn ghost sm', text: 'Watch', onclick: () => modal(el('h1', { text: a.business_name }), el('video', { src: a.media_url, controls: '', playsinline: '' }),
        el('div', { class: 'kv' }, el('b', { text: 'Button' }), el('span', { text: a.cta_label + ' → ' + a.cta_value }))) }),
      a.status === 'pending_review' ? el('button', { class: 'btn ok sm', text: 'Approve', onclick: () => act(() => api('/ads/' + a.id + '/approve', 'POST')) }) : null,
      ['pending_review', 'live'].includes(a.status) ? el('button', { class: 'btn bad sm', text: 'Reject', onclick: async () => { const r = await ask('Reject this ad'); if (r) act(() => api('/ads/' + a.id + '/reject', 'POST', { reason: r })); } }) : null,
      a.refund_state === 'due' ? el('button', { class: 'btn sm', text: 'Mark refunded', onclick: () => act(() => api('/ads/' + a.id + '/refunded', 'POST')) }) : null)));
  return el('div', {}, el('h3', { text: 'Business ads' }), el('div', { class: 'bar' }, sel),
    rows.length ? el('table', {}, el('thead', {}, el('tr', {}, ...['Business', 'Advertiser', 'Package', 'Status', 'Results', ''].map(h => el('th', { text: h })))), el('tbody', {}, body)) : el('p', { text: 'Nothing here.' }));
}
async function refunds() {
  const rows = (await api('/ads?status=rejected')).filter(a => a.refund_state === 'due');
  return el('div', {}, el('h3', { text: 'Refunds to pay' }),
    el('p', { class: 's', text: 'Rejected ads are refunded in full. Send the money back from your payment provider dashboard, then press Mark refunded.' }),
    rows.length ? el('table', {}, el('thead', {}, el('tr', {}, ...['Advertiser', 'Ad', 'Amount', ''].map(h => el('th', { text: h })))),
      el('tbody', {}, rows.map(a => el('tr', {}, el('td', { text: a.advertiser + ' (' + a.advertiser_email + ')' }), el('td', { text: a.business_name + ' · ' + a.title }),
        el('td', { text: a.price_label }), el('td', {}, el('button', { class: 'btn sm', text: 'Mark refunded', onclick: () => act(() => api('/ads/' + a.id + '/refunded', 'POST')) })))))) : el('p', { text: 'No refunds waiting.' }));
}

// ------------------------------------------------------ verification
async function verification() {
  const sel = el('select', {}, ...[['under_review', 'Under review'], ['more_info_required', 'More info needed'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['payment_pending', 'Unpaid'], ['', 'All']].map(([v, t]) => el('option', { value: v, text: t })));
  sel.value = window.__verFilter ?? 'under_review';
  sel.onchange = () => { window.__verFilter = sel.value; show('verification'); };
  const rows = await api('/verification?status=' + encodeURIComponent(sel.value));
  return el('div', {}, el('h3', { text: 'Verification requests' }), el('div', { class: 'bar' }, sel),
    rows.length ? el('table', {}, el('thead', {}, el('tr', {}, ...['Name', 'Account', 'Category', 'Status', 'Payment', ''].map(h => el('th', { text: h })))),
      el('tbody', {}, rows.map(a => el('tr', {}, el('td', { text: a.full_name }), el('td', { text: '@' + a.username }), el('td', { text: a.category.replace(/_/g, ' ') }),
        el('td', {}, pill(a.status)), el('td', {}, a.payment_status ? pill(a.payment_status) : '-'),
        el('td', {}, el('button', { class: 'btn sm', text: 'Open', onclick: () => openVerification(a.id) })))))) : el('p', { text: 'Nothing here.' }));
}
async function openVerification(id) {
  const d = await api('/verification/' + id);
  const docs = el('div', { class: 'docs' });
  for (const f of d.documents) {
    try {
      const r = await fetch('/console-api/verification-doc/' + f.id, { headers: { Authorization: 'Bearer ' + token } });
      if (!r.ok) continue;
      const url = URL.createObjectURL(await r.blob());
      docs.append(f.mime === 'application/pdf' ? el('a', { href: url, target: '_blank', rel: 'noopener', text: 'Open PDF: ' + f.name }) : el('img', { src: url, alt: f.name }));
    } catch (e) { /* skip */ }
  }
  const btn = (label, cls, action, needReason) => el('button', { class: 'btn sm ' + cls, text: label, onclick: async () => {
    let reason = '';
    if (needReason) { reason = await ask(label); if (!reason) return; }
    try { await api('/verification/' + id + '/' + action, 'POST', { reason }); document.querySelector('.modal')?.remove(); await show('verification'); refreshCounts(); } catch (e) { alert(e.message); }
  } });
  const m = modal(el('h1', { text: d.full_name + ' (@' + d.username + ')' }),
    el('div', { class: 'kv' }, el('b', { text: 'Status' }), pill(d.status), el('b', { text: 'Category' }), el('span', { text: d.category.replace(/_/g, ' ') }),
      el('b', { text: 'Reason' }), el('span', { text: d.reason }), el('b', { text: 'Website' }), el('span', { text: d.website || '-' }),
      el('b', { text: 'Social links' }), el('span', { text: (d.social_links || []).join('\n') || '-' }), el('b', { text: 'Notes' }), el('span', { text: d.notes || '-' }),
      el('b', { text: 'Payment' }), el('span', { text: d.payment ? d.payment.status + ' · ' + money(d.payment.amount_cents) : 'none' })),
    docs,
    el('div', { class: 'bar' },
      d.status === 'under_review' ? btn('Approve', 'ok', 'approve', false) : null,
      d.status === 'under_review' ? btn('Request more info', '', 'request-info', true) : null,
      ['under_review', 'more_info_required'].includes(d.status) ? btn('Reject', 'bad', 'reject', true) : null,
      d.status === 'approved' ? btn('Revoke badge', 'bad', 'revoke', true) : null));
}

// ------------------------------------------------------------ reports
async function reports() {
  const rows = await api('/reports?status=open');
  return el('div', {}, el('h3', { text: 'Open reports' }),
    rows.length ? el('table', {}, el('thead', {}, el('tr', {}, ...['Type', 'Reported', 'Reason', 'By', 'When', ''].map(h => el('th', { text: h })))),
      el('tbody', {}, rows.map(r => el('tr', {}, el('td', { text: r.type }), el('td', { text: r.reported || '-' }),
        el('td', {}, el('b', { text: r.reason.replace(/_/g, ' ') }), el('div', { class: 's', text: r.details })), el('td', { text: r.reporter || '-' }), el('td', { text: when(r.created_at) }),
        el('td', {}, el('button', { class: 'btn ghost sm', text: 'Dismiss', onclick: () => act(() => api('/reports/' + r.id + '/resolve', 'POST', { action: 'dismiss' })) }),
          el('button', { class: 'btn sm', text: 'Mark handled', onclick: () => act(() => api('/reports/' + r.id + '/resolve', 'POST', { action: 'actioned' })) }),
          r.reported_user_id ? el('button', { class: 'btn bad sm', text: 'Ban user', onclick: () => { if (confirm('Ban ' + r.reported + '?')) act(() => api('/reports/' + r.id + '/resolve', 'POST', { action: 'ban' })); } }) : null))))) : el('p', { text: 'No open reports.' }));
}

// -------------------------------------------------------------- users
async function users() {
  const q = el('input', { placeholder: 'Search username or email', value: window.__uq || '' });
  const f = el('select', {}, ...['all', 'active', 'inactive', 'banned', 'premium'].map(v => el('option', { value: v, text: v[0].toUpperCase() + v.slice(1) })));
  f.value = window.__uf || 'all';
  const go = () => { window.__uq = q.value; window.__uf = f.value; show('users'); };
  q.addEventListener('keydown', e => { if (e.key === 'Enter') go(); }); f.onchange = go;
  const d = await api('/users?q=' + encodeURIComponent(q.value) + '&filter=' + f.value);
  return el('div', {}, el('h3', { text: 'Users (' + num(d.total) + ')' }), el('div', { class: 'bar' }, q, f, el('button', { class: 'btn', text: 'Search', onclick: go })),
    el('table', {}, el('thead', {}, el('tr', {}, ...['User', 'Email', 'Country', 'Last seen', 'Tags', ''].map(h => el('th', { text: h })))),
      el('tbody', {}, d.users.map(u => el('tr', {}, el('td', { text: u.username }), el('td', { text: u.email }), el('td', { text: u.country || '-' }), el('td', { text: when(u.last_seen) }),
        el('td', {}, u.banned ? pill('banned') : null, u.premium ? pill('premium') : null, u.verified ? pill('verified') : null),
        el('td', {}, u.banned ? el('button', { class: 'btn ok sm', text: 'Unban', onclick: () => act(() => api('/users/' + u.id + '/unban', 'POST', {})) })
          : el('button', { class: 'btn bad sm', text: 'Ban', onclick: async () => { const r = await ask('Ban ' + u.username); if (r) act(() => api('/users/' + u.id + '/ban', 'POST', { reason: r })); } })))))));
}

async function audit() {
  const rows = await api('/audit');
  return el('div', {}, el('h3', { text: 'Audit log' }), el('table', {}, el('thead', {}, el('tr', {}, ...['When', 'Admin', 'Action', 'Target', 'IP'].map(h => el('th', { text: h })))),
    el('tbody', {}, rows.map(a => el('tr', {}, el('td', { text: when(a.at) }), el('td', { text: a.admin }), el('td', { text: a.action }), el('td', { text: a.target }), el('td', { text: a.ip }))))));
}

const VIEWS = { overview, ads, verification, reports, users, refunds, audit };
if (token) renderApp(); else renderLogin();
