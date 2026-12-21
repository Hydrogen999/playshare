/*
 * Zuno web shell  -  the website version of the app's AppShell (lib/screens/app_shell.dart)
 *  - mobile: bottom bar  Home | Chat | (+) | Reels | Celebs | Profile
 *  - desktop: left rail with the same items plus Games, Shop, Ranks...
 *  - applies Premium-only themes, shows the unread-notification badge
 *
 * Use:  <body data-z-shell>  ...  <script type="module" src="/static/js/shell.js"></script>
 * Other modules can import the helpers below (esc, toast, openSheet, avatar, ago ...).
 */
import { api } from "./api.js";

// ------------------------------------------------------------------ helpers
export const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export function ago(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const s = (Date.now() - d.getTime()) / 1000;
  if (s < 60) return "now";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  if (s < 86400 * 7) return Math.floor(s / 86400) + "d";
  return d.toLocaleDateString();
}

export function count(n) {
  n = Number(n) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
  return String(n);
}

const EMOJI = { fox: ["🦊", "#f97316"], tiger: ["🐯", "#eab308"], panda: ["🐼", "#64748b"], lion: ["🦁", "#d97706"], frog: ["🐸", "#22c55e"],
  octopus: ["🐙", "#ec4899"], unicorn: ["🦄", "#a855f7"], dragon: ["🐲", "#ef4444"], alien: ["👾", "#10b981"], robot: ["🤖", "#06b6d4"],
  ghost: ["👻", "#94a3b8"], wolf: ["🐺", "#475569"] };

/** Avatar for any user object from the API (uses the uploaded photo, else the emoji avatar). */
export function avatar(u, px = 40, ring = false) {
  u = u || {};
  const url = u.avatar_url;
  const e = EMOJI[u.avatar_id] || EMOJI.fox;
  const inner = url
    ? `<img class="z-avatar" src="${esc(url)}" width="${px}" height="${px}" style="width:${px}px;height:${px}px" alt="" loading="lazy">`
    : `<div class="z-avatar" style="width:${px}px;height:${px}px;background:${e[1]};font-size:${Math.round(px * 0.5)}px">${e[0]}</div>`;
  return ring ? `<div class="z-ring" style="display:inline-block">${inner}</div>` : inner;
}

export const verifiedBadge = () =>
  `<svg class="z-verified" viewBox="0 0 24 24" fill="currentColor" aria-label="Verified"><path d="M12 1l2.4 2.1 3.2-.3 1.1 3 2.8 1.6-.9 3.1.9 3.1-2.8 1.6-1.1 3-3.2-.3L12 23l-2.4-2.1-3.2.3-1.1-3-2.8-1.6.9-3.1-.9-3.1 2.8-1.6 1.1-3 3.2.3z"/><path d="M10.5 15.5l-3-3 1.4-1.4 1.6 1.6 4.6-4.6 1.4 1.4z" fill="#fff"/></svg>`;

export const nameWithBadge = (u) => `<span class="font-bold">${esc(u.username)}</span>${u.is_verified ? " " + verifiedBadge() : ""}`;

// Inline icons (24px, stroke style, rounded like the app's Material Rounded icons)
const I = (d, fill = false) =>
  `<svg viewBox="0 0 24 24" fill="${fill ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
export const icons = {
  home: I('<path d="M3 11.5 12 4l9 7.5"/><path d="M5 10v9a1 1 0 0 0 1 1h4v-6h4v6h4a1 1 0 0 0 1-1v-9"/>'),
  homeOn: I('<path d="M12 3.2 2.6 11a1 1 0 0 0 .65 1.76H5V20a1 1 0 0 0 1 1h4v-6h4v6h4a1 1 0 0 0 1-1v-7.24h1.75A1 1 0 0 0 21.4 11z"/>', true),
  chat: I('<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.5-4.6A8 8 0 1 1 21 12z"/>'),
  chatOn: I('<path d="M12 3a9 9 0 0 0-7.6 13.8L3 21l4.4-1.3A9 9 0 1 0 12 3z"/>', true),
  reels: I('<rect x="3" y="4" width="18" height="16" rx="4"/><path d="M10 9.2v5.6l4.6-2.8z" fill="currentColor"/>'),
  reelsOn: I('<path d="M7 3h10a4 4 0 0 1 4 4v10a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4V7a4 4 0 0 1 4-4zm3 6.2v5.6l4.6-2.8z" fill-rule="evenodd"/>', true),
  celebs: I('<path d="M12 2l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 15.4 6.8 18.1l1-5.8L3.5 8.2l5.9-.9z"/><path d="M8 21h8"/>'),
  celebsOn: I('<path d="M12 2l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 15.4 6.8 18.1l1-5.8L3.5 8.2l5.9-.9z"/><path d="M8 21.4h8" stroke="currentColor"/>', true),
  user: I('<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>'),
  userOn: I('<circle cx="12" cy="8" r="4.2"/><path d="M3.5 21.5a8.5 8.5 0 0 1 17 0z"/>', true),
  plus: I('<path d="M12 5v14M5 12h14" stroke-width="2.6"/>'),
  bell: I('<path d="M6 9a6 6 0 1 1 12 0c0 6 2.5 7.5 2.5 7.5h-17S6 15 6 9z"/><path d="M10 20a2 2 0 0 0 4 0"/>'),
  search: I('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>'),
  games: I('<path d="M6 8h12a4 4 0 0 1 4 4v2a3 3 0 0 1-5.2 2L15 14H9l-1.8 2A3 3 0 0 1 2 14v-2a4 4 0 0 1 4-4z"/><path d="M8 11v2M7 12h2M15.5 11.5h.01M17.5 13h.01"/>'),
  shop: I('<path d="M4 7h16l-1.2 12.2a1 1 0 0 1-1 .8H6.2a1 1 0 0 1-1-.8z"/><path d="M8.5 7V6a3.5 3.5 0 0 1 7 0v1"/>'),
  trophy: I('<path d="M8 4h8v5a4 4 0 0 1-8 0z"/><path d="M8 6H4v1a3 3 0 0 0 3 3M16 6h4v1a3 3 0 0 1-3 3M12 13v4M8 21h8M10 17h4"/>'),
  settings: I('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 0 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 0 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 0 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 0 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>'),
  heart: I('<path d="M12 21s-7.5-4.6-9.5-9.2C1.2 8.6 3 5 6.5 5c2 0 3.5 1.1 5.5 3.3C14 6.1 15.5 5 17.5 5 21 5 22.8 8.6 21.5 11.8 19.5 16.4 12 21 12 21z"/>'),
  comment: I('<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.5-4.6A8 8 0 1 1 21 12z"/>'),
  share: I('<path d="M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7M16 6l-4-4-4 4M12 2v13"/>'),
  eye: I('<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>'),
  close: I('<path d="M6 6l12 12M18 6 6 18"/>'),
  back: I('<path d="M15 5l-7 7 7 7"/>'),
  crown: I('<path d="M3 8l4.5 4L12 5l4.5 7L21 8l-2 11H5z"/>'),
  gift: I('<rect x="3" y="8" width="18" height="13" rx="2"/><path d="M12 8v13M3 12h18M12 8c-3 0-5-1-5-3a2 2 0 0 1 3.5-1.3C11.7 5 12 8 12 8zm0 0c3 0 5-1 5-3a2 2 0 0 0-3.5-1.3C12.3 5 12 8 12 8z"/>'),
  movie: I('<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M8 4l2 5M14 4l2 5"/>'),
  smile: I('<circle cx="12" cy="12" r="9"/><path d="M8 14s1.5 2.5 4 2.5S16 14 16 14M9 9.5h.01M15 9.5h.01"/>'),
  star: I('<path d="M12 2l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 15.4 6.8 18.1l1-5.8L3.5 8.2l5.9-.9z"/>'),
};

// ------------------------------------------------------------------ toast + sheet
export function toast(msg, ms = 3200) {
  let box = document.getElementById("z-toasts");
  if (!box) { box = document.createElement("div"); box.id = "z-toasts"; document.body.appendChild(box); }
  const t = document.createElement("div");
  t.className = "z-toast";
  t.textContent = msg;
  box.appendChild(t);
  setTimeout(() => { t.style.opacity = "0"; t.style.transition = "opacity .25s"; setTimeout(() => t.remove(), 260); }, ms);
}
window.zToast = toast;

/** Opens a bottom sheet (centered dialog on desktop). Returns close(). */
export function openSheet(html, { center = false, onClose } = {}) {
  const scrim = document.createElement("div");
  scrim.className = "z-scrim";
  const sheet = document.createElement("div");
  sheet.className = "z-sheet" + (center ? " z-sheet-center" : "");
  sheet.setAttribute("role", "dialog");
  sheet.innerHTML = html;
  const close = () => { scrim.remove(); sheet.remove(); document.removeEventListener("keydown", onKey); onClose && onClose(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  scrim.addEventListener("click", close);
  document.addEventListener("keydown", onKey);
  document.body.append(scrim, sheet);
  sheet.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", close));
  return { close, el: sheet };
}

// ------------------------------------------------------------------ session
let _me = null;
export async function getMe() {
  if (_me) return _me;
  try { _me = await api.me(); } catch { _me = null; }
  return _me;
}
export const isLoggedIn = () => !!api.getToken();

// ------------------------------------------------------------------ nav
const MAIN = [
  { id: "home", href: "/home", label: "Home", icon: "home", on: "homeOn", match: ["/home"] },
  { id: "chat", href: "/friends", label: "Chat", icon: "chat", on: "chatOn", match: ["/friends"] },
  { plus: true },
  { id: "reels", href: "/reels", label: "Reels", icon: "reels", on: "reelsOn", match: ["/reels"] },
  { id: "celebs", href: "/celebs", label: "Celebs", icon: "celebs", on: "celebsOn", match: ["/celebs"] },
  { id: "profile", href: "/profile", label: "Profile", icon: "user", on: "userOn", match: ["/profile", "/user", "/settings"] },
];
const SIDE_EXTRA = [
  { id: "games", href: "/dashboard", label: "Games", icon: "games", match: ["/dashboard", "/lobby", "/room", "/tournaments", "/battlepass", "/achievements"] },
  { id: "shop", href: "/shop", label: "Shop", icon: "shop", match: ["/shop", "/buy"] },
  { id: "ranks", href: "/leaderboards", label: "Leaderboards", icon: "trophy", match: ["/leaderboards"] },
  { id: "alerts", href: "/notifications", label: "Notifications", icon: "bell", match: ["/notifications"] },
  { id: "premium", href: "/premium", label: "Premium", icon: "crown", match: ["/premium"] },
  { id: "settings", href: "/settings", label: "Settings", icon: "settings", match: ["/settings"] },
];

const here = () => location.pathname.replace(/\/+$/, "") || "/";
const isOn = (item) => item.match.some((m) => here() === m || here().startsWith(m + "/"));

export function openCreate() {
  const row = (color, icon, title, sub, id) =>
    `<button class="z-row" data-act="${id}"><span class="tile" style="background:rgb(var(--z-${color}) / .16);color:rgb(var(--z-${color}))">${icons[icon].replace("<svg", '<svg width="22" height="22"')}</span>
     <span><span class="t block">${title}</span><span class="s block">${sub}</span></span></button>`;
  const s = openSheet(
    row("pink", "movie", "New video", "Anyone can post, verified or not", "reel") +
    row("green", "star", "Celeb post", "Photo or video for the Celebs page (verified only)", "post") +
    row("gold", "smile", "New status", "Add to your story for friends", "status") +
    row("cyan", "games", "Play a game", "Chess, Ludo, tournaments and rewards", "games"),
    { center: false }
  );
  s.el.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-act]");
    if (!b) return;
    const a = b.dataset.act;
    if (a === "games") { location.href = "/dashboard"; return; }
    if (a === "reel") { location.href = "/reels?new=1"; return; }
    if (a === "status") { location.href = "/home?status=1"; return; }
    if (a === "post") {
      const me = await getMe();
      if (me && me.is_verified !== true) {
        s.close();
        toast("Celeb posts are for verified accounts. You can apply from the Zuno app.");
        return;
      }
      location.href = "/celebs?new=1";
    }
  });
}

function mountShell() {
  document.body.classList.add("z-has-shell", "z-glow");

  const mobileItems = MAIN.map((it) => {
    if (it.plus) return `<div class="z-plus-wrap"><button class="z-plus" id="zPlus" aria-label="Create">${icons.plus}</button></div>`;
    const on = isOn(it);
    return `<a class="z-item ${on ? "is-on" : ""}" href="${it.href}">${icons[on ? it.on : it.icon]}<span>${it.label}</span>${it.id === "chat" ? '<span id="zChatDot" class="z-badge-dot z-dot hidden"></span>' : ""}</a>`;
  }).join("");

  const sideItem = (it) => {
    const on = isOn(it);
    return `<a class="z-item ${on ? "is-on" : ""}" href="${it.href}">${icons[on && it.on ? it.on : it.icon]}<span>${it.label}</span>${it.id === "alerts" ? '<span id="zBellBadge" class="z-badge-dot hidden" style="margin-left:auto"></span>' : ""}</a>`;
  };

  const nav = document.createElement("nav");
  nav.className = "z-nav";
  nav.setAttribute("aria-label", "Main");
  nav.innerHTML = `<div class="z-nav-in">${mobileItems}</div>`;

  const side = document.createElement("aside");
  side.className = "z-side";
  side.innerHTML = `
    <a class="z-logo" href="/home"><img class="z-mark" src="/static/img/zuno_icon.png" alt=""><span>Zuno</span></a>
    ${MAIN.filter((m) => !m.plus).map(sideItem).join("")}
    <button class="z-btn z-create" id="zPlusSide">${icons.plus.replace("<svg", '<svg width="20" height="20"')} Create</button>
    <div class="z-sep"></div>
    ${SIDE_EXTRA.map(sideItem).join("")}
    <a class="z-me" href="/profile" id="zMe" hidden><span id="zMeAv"></span><span><span class="nm block" id="zMeName"></span><span class="sub block" id="zMeSub"></span></span></a>`;

  document.body.append(nav, side);
  document.getElementById("zPlus").addEventListener("click", openCreate);
  document.getElementById("zPlusSide").addEventListener("click", openCreate);
}

async function hydrate() {
  if (!isLoggedIn()) return;
  const me = await getMe();
  if (me && me.profile) {
    if (window.ZunoTheme) window.ZunoTheme.enforce(!!me.profile.is_premium);
    const box = document.getElementById("zMe");
    if (box) {
      box.hidden = false;
      document.getElementById("zMeAv").innerHTML = avatar({ avatar_id: me.profile.avatar_id, avatar_url: me.profile.avatar_url }, 36);
      document.getElementById("zMeName").textContent = me.username;
      document.getElementById("zMeSub").textContent = "Level " + (me.profile.level ?? 1);
    }
  }
  try {
    const c = await api.unreadNotificationCount();
    const n = (c && c.count) || 0;
    const b = document.getElementById("zBellBadge");
    if (b && n) { b.textContent = n > 99 ? "99+" : n; b.classList.remove("hidden"); }
    document.querySelectorAll("[data-bell-badge]").forEach((el) => { if (n) { el.textContent = n > 99 ? "99+" : n; el.classList.remove("hidden"); } });
  } catch { /* badge is optional */ }
}

// ------------------------------------------------------------------ admin-controlled banner (Admin > App settings)
export async function showBanner() {
  try {
    const r = await fetch("/api/v1/app/config");
    if (!r.ok) return null;
    const cfg = await r.json();
    const b = cfg.banner;
    if (b && b.on && b.text && !document.getElementById("z-banner")) {
      const colors = { info: "--z-cyan", warning: "--z-gold", danger: "--z-red" };
      const bar = document.createElement("div");
      bar.id = "z-banner";
      bar.setAttribute("role", "status");
      bar.style.cssText = `position:relative;z-index:70;text-align:center;font-size:13.5px;font-weight:600;padding:9px 14px;background:rgb(var(${colors[b.level] || "--z-cyan"}) / .16);border-bottom:1px solid rgb(var(${colors[b.level] || "--z-cyan"}) / .45);color:rgb(var(--z-text))`;
      bar.textContent = b.text;
      document.body.prepend(bar);
    }
    return cfg;
  } catch { return null; }
}

if (document.body && document.body.hasAttribute("data-z-shell")) {
  mountShell();
  hydrate();
  showBanner();
}
