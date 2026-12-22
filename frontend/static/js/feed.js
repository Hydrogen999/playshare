/*
 * Reusable social components for the Zuno web pages
 * (Home feed, Reels, Celebs, Search, Notifications).
 * Same endpoints the Flutter app uses; nothing on the backend changes.
 */
import { api } from "./api.js";
import { esc, ago, count, avatar, nameWithBadge, icons, toast, openSheet, getMe } from "./shell.js";

const $ = (sel, root = document) => root.querySelector(sel);
export const isVideo = (url) => /\.(mp4|mov|webm)(\?|$)/i.test(url || "");

export const skeletonCard = () => `
  <div class="z-card z-post" style="padding:14px">
    <div style="display:flex;gap:10px;align-items:center;margin-bottom:12px">
      <div class="z-skel" style="width:40px;height:40px;border-radius:50%"></div>
      <div style="flex:1"><div class="z-skel" style="height:12px;width:40%;margin-bottom:6px"></div><div class="z-skel" style="height:10px;width:24%"></div></div>
    </div>
    <div class="z-skel" style="height:260px;border-radius:14px"></div>
  </div>`;

export function emptyState(icon, title, sub = "", action = "") {
  return `<div class="z-empty"><div class="ico">${icon}</div><h3>${esc(title)}</h3><p>${esc(sub)}</p>${action}</div>`;
}
export function errorState(msg, retryId = "zRetry") {
  return emptyState("⚠️", "Something went wrong", msg || "Please try again.",
    `<button class="z-btn z-btn-outline z-btn-sm" id="${retryId}" style="margin-top:14px">Try again</button>`);
}

// ---------------------------------------------------------------- follow
export async function toggleFollow(userId, btn, following) {
  btn.disabled = true;
  try {
    if (following) await api.del(`/follow/${userId}`); else await api.post(`/follow/${userId}`);
    return !following;
  } catch (e) { toast(e.message); return following; }
  finally { btn.disabled = false; }
}

function followBtnHTML(author, following) {
  return `<button class="z-btn z-btn-sm ${following ? "z-btn-ghost" : ""}" data-follow="${esc(author.id)}" data-following="${following ? 1 : 0}">${following ? "Following" : "Follow"}</button>`;
}

// ---------------------------------------------------------------- comments sheet
/** kind: "reels" | "life"  ->  /reels/{id}/comments  or  /life/posts/{id}/comments */
export function openComments(kind, id, onCount) {
  const base = kind === "life" ? `/life/posts/${id}/comments` : `/reels/${id}/comments`;
  const delBase = kind === "life" ? "/life/comments/" : "/reels/comments/";
  const s = openSheet(`
    <div style="padding:4px 14px 8px">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">
        <h3 style="font-weight:800;font-size:18px">Comments</h3>
        <button class="z-icon-btn" data-close aria-label="Close">${icons.close}</button>
      </div>
      <div id="zcList" style="min-height:140px;max-height:46vh;overflow:auto;display:grid;gap:12px;align-content:start"></div>
      <div style="display:flex;gap:8px;margin-top:12px">
        <input id="zcInput" class="z-input" maxlength="500" placeholder="Add a comment…" style="padding:12px 14px">
        <button class="z-btn" id="zcSend" style="min-height:46px">Send</button>
      </div>
    </div>`, { center: true });
  const list = $("#zcList", s.el);

  const render = (rows) => {
    if (!rows.length) { list.innerHTML = `<p class="z-sub" style="text-align:center;padding:30px 0">No comments yet. Say something nice.</p>`; return; }
    list.innerHTML = rows.map((c) => `
      <div style="display:flex;gap:10px" data-cid="${esc(c.id)}">
        ${avatar(c.author, 34)}
        <div style="flex:1;min-width:0">
          <div style="font-size:13px">${nameWithBadge(c.author)} <span class="z-sub" style="font-size:12px">${ago(c.created_at)}</span></div>
          <div style="font-size:14px;word-break:break-word">${esc(c.text)}</div>
        </div>
        ${c.can_delete ? `<button class="z-icon-btn" data-del="${esc(c.id)}" style="width:30px;height:30px" aria-label="Delete">${icons.close.replace("<svg", '<svg width="16" height="16"')}</button>` : ""}
      </div>`).join("");
  };
  const load = async () => {
    list.innerHTML = `<div class="z-skel" style="height:44px"></div><div class="z-skel" style="height:44px"></div>`;
    try { render(await api.get(base)); } catch (e) { list.innerHTML = `<p class="z-sub">${esc(e.message)}</p>`; }
  };
  load();

  const send = async () => {
    const inp = $("#zcInput", s.el); const text = inp.value.trim();
    if (!text) return;
    const btn = $("#zcSend", s.el); btn.disabled = true;
    try {
      const r = await api.post(base, { text });
      inp.value = "";
      if (onCount && r && r.comments != null) onCount(r.comments);
      await load();
    } catch (e) { toast(e.message); }
    btn.disabled = false;
  };
  $("#zcSend", s.el).addEventListener("click", send);
  $("#zcInput", s.el).addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
  list.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-del]"); if (!b) return;
    try { await api.del(delBase + b.dataset.del); await load(); if (onCount) onCount(null, -1); } catch (er) { toast(er.message); }
  });
}

// ---------------------------------------------------------------- viewing + liking
const viewed = new Set();
export function watchVisible(el, onVisible, threshold = 0.6) {
  const io = new IntersectionObserver((entries) => {
    entries.forEach((en) => onVisible(en.target, en.isIntersecting && en.intersectionRatio >= threshold));
  }, { threshold: [0, threshold, 1] });
  io.observe(el);
  return io;
}
export function countView(kind, id) {
  const key = kind + id;
  if (viewed.has(key)) return;
  viewed.add(key);
  api.post(kind === "life" ? `/life/posts/${id}/view` : `/reels/${id}/view`).catch(() => {});
}

export async function shareLink(reel) {
  const url = `${location.origin}/r/${reel.id}`;
  try {
    if (navigator.share) await navigator.share({ title: `${reel.author.username} on Zuno`, url });
    else { await navigator.clipboard.writeText(url); toast("Link copied"); }
    api.post(`/reels/${reel.id}/share`).catch(() => {});
  } catch { /* cancelled */ }
}

// ---------------------------------------------------------------- reel card (Home feed)
export function reelCardHTML(r) {
  const a = r.author;
  return `
  <article class="z-card z-post z-fade-up" data-reel="${esc(r.id)}" style="margin-bottom:16px">
    <div style="display:flex;align-items:center;gap:10px;padding:12px 14px">
      <a href="/user?id=${esc(a.id)}" style="display:flex">${avatar(a, 40)}</a>
      <div style="flex:1;min-width:0;line-height:1.15">
        <a href="/user?id=${esc(a.id)}" style="color:inherit;text-decoration:none">${nameWithBadge(a)}</a>
        <div class="z-sub" style="font-size:12px">${r.created_at ? ago(r.created_at) : ""}${r.sound && r.sound.title ? " · ♪ " + esc(r.sound.title) : ""}</div>
      </div>
      ${r.mine || a.is_following ? (r.mine ? "" : followBtnHTML(a, true)) : followBtnHTML(a, false)}
    </div>
    <div style="position:relative;background:#000">
      <video src="${esc(r.media_url)}" ${r.cover_url ? `poster="${esc(r.cover_url)}"` : ""} playsinline loop muted preload="metadata" style="max-height:620px"></video>
      <button class="z-icon-btn" data-mute style="position:absolute;right:10px;bottom:10px;background:rgba(0,0,0,.55);color:#fff;width:34px;height:34px" aria-label="Sound">🔇</button>
    </div>
    ${r.caption ? `<p style="padding:12px 14px 0;font-size:14px;word-break:break-word">${esc(r.caption)}</p>` : ""}
    <div style="display:flex;align-items:center;gap:4px;padding:8px 8px 10px">
      <button class="z-act ${r.liked_by_me ? "is-liked" : ""}" data-like>${icons.heart}<span data-n="likes">${count(r.likes)}</span></button>
      <button class="z-act" data-comment>${icons.comment}<span data-n="comments">${count(r.comments)}</span></button>
      <button class="z-act" data-share>${icons.share}<span>${count(r.shares)}</span></button>
      <span class="z-sub" style="margin-left:auto;font-size:12px;display:flex;align-items:center;gap:4px;padding-right:8px">${icons.eye.replace("<svg", '<svg width="16" height="16"')}${count(r.views)}</span>
    </div>
  </article>`;
}

/** Wire up one rendered reel card (works for Home cards). */
export function wireReelCard(card, r) {
  const video = $("video", card);
  const sync = (el, vis) => {
    if (vis) { video.play().catch(() => {}); countView("reels", r.id); } else video.pause();
  };
  watchVisible(card, sync, 0.6);
  $("[data-mute]", card).addEventListener("click", (e) => {
    video.muted = !video.muted; e.currentTarget.textContent = video.muted ? "🔇" : "🔊";
  });
  video.addEventListener("click", () => { video.paused ? video.play() : video.pause(); });
  video.addEventListener("dblclick", () => likeReel(card, r, true));
  $("[data-like]", card).addEventListener("click", () => likeReel(card, r));
  $("[data-comment]", card).addEventListener("click", () =>
    openComments("reels", r.id, (n, delta) => {
      r.comments = n != null ? n : Math.max(0, r.comments + (delta || 0));
      $('[data-n="comments"]', card).textContent = count(r.comments);
    }));
  $("[data-share]", card).addEventListener("click", () => shareLink(r));
  card.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-follow]"); if (!b) return;
    const now = await toggleFollow(b.dataset.follow, b, b.dataset.following === "1");
    document.querySelectorAll(`[data-follow="${b.dataset.follow}"]`).forEach((x) => {
      x.dataset.following = now ? "1" : "0"; x.textContent = now ? "Following" : "Follow"; x.classList.toggle("z-btn-ghost", now);
    });
  });
}

export async function likeReel(card, r, onlyLike = false) {
  if (onlyLike && r.liked_by_me) return;
  const btn = $("[data-like]", card);
  try {
    const res = await api.post(`/reels/${r.id}/like`);
    r.liked_by_me = res.liked; r.likes = res.likes;
    btn.classList.toggle("is-liked", res.liked);
    $('[data-n="likes"]', card).textContent = count(res.likes);
  } catch (e) { toast(e.message); }
}

// ---------------------------------------------------------------- stories (status)
const STATUS_MS = 5000;

export function groupStatuses(list, meId) {
  const by = new Map();
  [...list].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at))).forEach((s) => {
    if (!by.has(s.user_id)) by.set(s.user_id, { user: s, items: [] });
    by.get(s.user_id).items.push(s);
  });
  const groups = [...by.values()];
  groups.sort((a, b) => (b.user.user_id === meId) - (a.user.user_id === meId));
  return groups;
}

export function openStatusViewer(groups, startIdx, meId) {
  let gi = startIdx, ii = 0, timer = null, raf = null;
  const ov = document.createElement("div");
  ov.style.cssText = "position:fixed;inset:0;z-index:150;background:#000;display:flex;align-items:center;justify-content:center";
  ov.innerHTML = `<div id="zsv" style="position:relative;width:min(100vw,460px);height:100%;max-height:100dvh;background:#000;overflow:hidden"></div>`;
  document.body.appendChild(ov);
  const box = $("#zsv", ov);

  const close = () => { clearTimeout(timer); cancelAnimationFrame(raf); document.removeEventListener("keydown", key); ov.remove(); };
  const key = (e) => { if (e.key === "Escape") close(); if (e.key === "ArrowRight") next(); if (e.key === "ArrowLeft") prev(); };
  document.addEventListener("keydown", key);

  const next = () => { const g = groups[gi]; if (ii < g.items.length - 1) { ii++; show(); } else if (gi < groups.length - 1) { gi++; ii = 0; show(); } else close(); };
  const prev = () => { if (ii > 0) { ii--; show(); } else if (gi > 0) { gi--; ii = 0; show(); } };

  function show() {
    clearTimeout(timer); cancelAnimationFrame(raf);
    const g = groups[gi]; const s = g.items[ii]; const u = g.user;
    const media = s.media_url;
    const vid = isVideo(media);
    const bars = g.items.map((_, k) => `<div style="flex:1;height:3px;border-radius:3px;background:rgba(255,255,255,.3);overflow:hidden"><div data-bar="${k}" style="height:100%;width:${k < ii ? 100 : 0}%;background:#fff"></div></div>`).join("");
    const hasText = s.content && s.content.trim();
    box.innerHTML = `
      <div style="position:absolute;inset:0;display:grid;place-items:center;${!media ? "background:linear-gradient(135deg,rgb(var(--z-brand)),rgb(var(--z-cyan)))" : ""}">
        ${media ? (vid ? `<video id="zsvVid" src="${esc(media)}" autoplay playsinline style="width:100%;height:100%;object-fit:contain"></video>` : `<img src="${esc(media)}" alt="" style="width:100%;height:100%;object-fit:contain">`) : ""}
        ${!media && hasText ? `<p style="padding:32px;font-size:28px;font-weight:700;text-align:center;color:#fff;word-break:break-word">${esc(s.content)}</p>` : ""}
      </div>
      <div style="position:absolute;top:0;left:0;right:0;padding:calc(10px + env(safe-area-inset-top,0px)) 12px 28px;background:linear-gradient(rgba(0,0,0,.6),transparent)">
        <div style="display:flex;gap:4px;margin-bottom:10px">${bars}</div>
        <div style="display:flex;align-items:center;gap:10px;color:#fff">${avatar(u, 36)}<div style="flex:1;line-height:1.1">${nameWithBadge(u)}<div style="font-size:12px;opacity:.8">${ago(s.created_at)}</div></div>
          <button class="z-icon-btn" data-x style="color:#fff" aria-label="Close">${icons.close}</button></div>
      </div>
      ${media && hasText ? `<div style="position:absolute;left:0;right:0;bottom:0;padding:40px 18px 28px;background:linear-gradient(transparent,rgba(0,0,0,.7));color:#fff;font-size:16px">${esc(s.content)}</div>` : ""}
      ${u.user_id === meId && g.items[ii].viewers ? `<div style="position:absolute;left:14px;bottom:14px;color:#fff;font-size:13px;background:rgba(0,0,0,.5);padding:6px 12px;border-radius:999px">👁 ${s.viewers.length} view${s.viewers.length === 1 ? "" : "s"}</div>` : ""}
      <div data-prev style="position:absolute;left:0;top:70px;bottom:60px;width:35%"></div>
      <div data-next style="position:absolute;right:0;top:70px;bottom:60px;width:65%"></div>`;
    $("[data-x]", box).onclick = close;
    $("[data-prev]", box).onclick = prev;
    $("[data-next]", box).onclick = next;
    if (u.user_id !== meId) api.post(`/friends/status/${s.id}/view`).catch(() => {});

    const bar = $(`[data-bar="${ii}"]`, box);
    const v = $("#zsvVid", box);
    if (v) {
      v.onended = next;
      const tick = () => { if (v.duration) bar.style.width = (v.currentTime / v.duration * 100) + "%"; raf = requestAnimationFrame(tick); };
      tick();
    } else {
      const t0 = performance.now();
      const tick = (t) => { const p = Math.min(1, (t - t0) / STATUS_MS); bar.style.width = p * 100 + "%"; if (p < 1) raf = requestAnimationFrame(tick); };
      raf = requestAnimationFrame(tick);
      timer = setTimeout(next, STATUS_MS);
    }
  }
  show();
}

/** Same limits as the server (8 MB photo, 30 MB video): say so before a slow upload fails. */
export function sizeProblem(f) {
  if (!f) return "";
  const mb = f.size / 1048576;
  if (f.type.startsWith("video") && f.size > 30 * 1048576) return `That video is ${mb.toFixed(0)} MB. The limit is 30 MB. Trim it or pick a shorter one.`;
  if (f.type.startsWith("image") && f.size > 8 * 1048576) return `That photo is ${mb.toFixed(0)} MB. The limit is 8 MB.`;
  return "";
}

export function openStatusComposer(onDone) {
  const s = openSheet(`
    <div style="padding:4px 16px 10px">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
        <h3 style="font-weight:800;font-size:18px">New status</h3>
        <button class="z-icon-btn" data-close aria-label="Close">${icons.close}</button>
      </div>
      <p class="z-sub" style="margin-bottom:10px">Friends can see it for 24 hours.</p>
      <textarea id="stText" class="z-input" rows="3" maxlength="300" placeholder="What's on your mind?"></textarea>
      <label class="z-btn z-btn-ghost" style="margin-top:10px;cursor:pointer">
        📷 Add photo or video <input id="stFile" type="file" accept="image/*,video/*" hidden>
      </label>
      <div id="stPrev" style="margin-top:10px"></div>
      <p id="stErr" class="z-error hidden" style="margin-top:10px"></p>
      <button id="stPost" class="z-btn z-btn-block" style="margin-top:14px">Post status</button>
    </div>`, { center: true });
  const file = $("#stFile", s.el);
  file.addEventListener("change", () => {
    const f = file.files[0]; const prev = $("#stPrev", s.el);
    if (!f) { prev.innerHTML = ""; return; }
    const u = URL.createObjectURL(f);
    prev.innerHTML = f.type.startsWith("video") ? `<video src="${u}" controls style="width:100%;max-height:240px;border-radius:14px"></video>` : `<img src="${u}" style="width:100%;max-height:240px;object-fit:cover;border-radius:14px">`;
  });
  $("#stPost", s.el).addEventListener("click", async (e) => {
    const text = $("#stText", s.el).value.trim(); const f = file.files[0];
    const err = $("#stErr", s.el);
    if (!text && !f) { err.textContent = "Write something or add a photo."; err.classList.remove("hidden"); return; }
    const big = sizeProblem(f); if (big) { err.textContent = big; err.classList.remove("hidden"); return; }
    const b = e.currentTarget; b.classList.add("is-loading");
    try {
      const fd = new FormData(); fd.append("content", text); if (f) fd.append("media", f);
      await api.upload("/friends/status", fd);
      s.close(); toast("Status posted"); onDone && onDone();
    } catch (er) { err.textContent = er.message; err.classList.remove("hidden"); b.classList.remove("is-loading"); }
  });
}

// ---------------------------------------------------------------- upload sheets
export function openReelUpload(onDone) {
  const s = openSheet(`
    <div style="padding:4px 16px 10px">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
        <h3 style="font-weight:800;font-size:18px">New video</h3>
        <button class="z-icon-btn" data-close aria-label="Close">${icons.close}</button>
      </div>
      <label class="z-btn z-btn-ghost z-btn-block" style="cursor:pointer">🎬 Choose a video <input id="rvFile" type="file" accept="video/mp4,video/quicktime,video/webm" hidden></label>
      <div id="rvPrev" style="margin-top:10px"></div>
      <textarea id="rvCap" class="z-input" rows="2" maxlength="300" placeholder="Write a caption… use #hashtags" style="margin-top:10px"></textarea>
      <div style="display:grid;gap:8px;margin-top:10px">
        <label class="z-label" style="margin:0">Who can see it</label>
        <select id="rvVis" class="z-input"><option value="public">Everyone</option><option value="followers">Followers only</option><option value="private">Only me</option></select>
        <label style="display:flex;gap:8px;align-items:center;font-size:14px"><input id="rvDl" type="checkbox" checked> Allow downloads</label>
      </div>
      <p id="rvErr" class="z-error hidden" style="margin-top:10px"></p>
      <button id="rvPost" class="z-btn z-btn-block" style="margin-top:14px">Post video</button>
    </div>`, { center: true });
  const file = $("#rvFile", s.el);
  file.addEventListener("change", () => {
    const f = file.files[0]; if (!f) return;
    $("#rvPrev", s.el).innerHTML = `<video src="${URL.createObjectURL(f)}" controls playsinline style="width:100%;max-height:260px;border-radius:14px;background:#000"></video>`;
  });
  $("#rvPost", s.el).addEventListener("click", async (e) => {
    const f = file.files[0]; const err = $("#rvErr", s.el);
    if (!f) { err.textContent = "Choose a video first."; err.classList.remove("hidden"); return; }
    const big = sizeProblem(f); if (big) { err.textContent = big; err.classList.remove("hidden"); return; }
    const b = e.currentTarget; b.classList.add("is-loading"); err.classList.add("hidden");
    try {
      const caption = $("#rvCap", s.el).value.trim();
      const tags = (caption.match(/#([\p{L}\p{N}_]+)/gu) || []).map((t) => t.slice(1).toLowerCase());
      const fd = new FormData();
      fd.append("caption", caption);
      fd.append("allow_download", $("#rvDl", s.el).checked ? "true" : "false");
      fd.append("visibility", $("#rvVis", s.el).value);
      if (tags.length) fd.append("hashtags", [...new Set(tags)].join(","));
      fd.append("file", f);
      await api.upload("/reels", fd);
      s.close(); toast("Video posted"); onDone && onDone();
    } catch (er) { err.textContent = er.message; err.classList.remove("hidden"); b.classList.remove("is-loading"); }
  });
}

export function openLifeUpload(onDone) {
  const s = openSheet(`
    <div style="padding:4px 16px 10px">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
        <h3 style="font-weight:800;font-size:18px">Celeb post</h3>
        <button class="z-icon-btn" data-close aria-label="Close">${icons.close}</button>
      </div>
      <p class="z-sub" style="margin-bottom:10px">Photo or video for the Celebs page. Posts disappear after 3 days.</p>
      <label class="z-btn z-btn-ghost z-btn-block" style="cursor:pointer">📷 Choose photo or video <input id="lpFile" type="file" accept="image/*,video/*" hidden></label>
      <div id="lpPrev" style="margin-top:10px"></div>
      <textarea id="lpCap" class="z-input" rows="2" maxlength="300" placeholder="Caption" style="margin-top:10px"></textarea>
      <p id="lpErr" class="z-error hidden" style="margin-top:10px"></p>
      <button id="lpPost" class="z-btn z-btn-block" style="margin-top:14px">Post</button>
    </div>`, { center: true });
  const file = $("#lpFile", s.el);
  file.addEventListener("change", () => {
    const f = file.files[0]; if (!f) return; const u = URL.createObjectURL(f);
    $("#lpPrev", s.el).innerHTML = f.type.startsWith("video") ? `<video src="${u}" controls style="width:100%;max-height:240px;border-radius:14px"></video>` : `<img src="${u}" style="width:100%;max-height:240px;object-fit:cover;border-radius:14px">`;
  });
  $("#lpPost", s.el).addEventListener("click", async (e) => {
    const f = file.files[0]; const err = $("#lpErr", s.el);
    if (!f) { err.textContent = "Choose a photo or video first."; err.classList.remove("hidden"); return; }
    const big = sizeProblem(f); if (big) { err.textContent = big; err.classList.remove("hidden"); return; }
    const b = e.currentTarget; b.classList.add("is-loading");
    try {
      const fd = new FormData(); fd.append("caption", $("#lpCap", s.el).value.trim()); fd.append("file", f);
      await api.upload("/life/posts", fd);
      s.close(); toast("Posted"); onDone && onDone();
    } catch (er) { err.textContent = er.message; err.classList.remove("hidden"); b.classList.remove("is-loading"); }
  });
}

// ---------------------------------------------------------------- celebs card
export function timeLeft(iso) {
  const ms = new Date(iso) - Date.now();
  if (isNaN(ms) || ms <= 0) return "Expired";
  const d = Math.floor(ms / 864e5), h = Math.floor(ms / 36e5) % 24, m = Math.floor(ms / 6e4) % 60;
  if (d >= 1) return `${d}d ${h}h left`;
  if (h >= 1) return `${h}h ${m}m left`;
  return `${Math.max(1, m)}m left`;
}

export function lifeCardHTML(p) {
  const a = p.author;
  const vid = p.media_kind === "video";
  return `
  <article class="z-card z-post z-fade-up" data-life="${esc(p.id)}" style="margin-bottom:16px">
    <div style="display:flex;align-items:center;gap:10px;padding:12px 14px">
      <a href="/user?id=${esc(a.id)}" style="display:flex">${avatar(a, 42, true)}</a>
      <div style="flex:1;min-width:0;line-height:1.15">
        <a href="/user?id=${esc(a.id)}" style="color:inherit;text-decoration:none">${nameWithBadge(a)}</a>
        ${a.top_award ? `<div style="font-size:12px;color:rgb(var(--z-gold))">🏆 ${esc(a.top_award.name || a.top_award)}</div>` : ""}
      </div>
      <span class="z-chip" style="cursor:default;font-size:12px;padding:4px 10px">⏳ ${esc(timeLeft(p.expires_at))}</span>
    </div>
    ${vid ? `<video src="${esc(p.media_url)}" playsinline loop muted controls preload="metadata" style="max-height:620px"></video>` : `<img class="media" src="${esc(p.media_url)}" alt="" loading="lazy">`}
    ${p.caption ? `<p style="padding:12px 14px 0;font-size:14px;word-break:break-word">${esc(p.caption)}</p>` : ""}
    <div style="display:flex;align-items:center;gap:4px;padding:8px 8px 10px">
      <button class="z-act ${p.liked_by_me ? "is-liked" : ""}" data-like>${icons.heart}<span data-n="likes">${count(p.likes)}</span></button>
      <button class="z-act" data-comment>${icons.comment}<span data-n="comments">${count(p.comments)}</span></button>
      <span class="z-sub" style="margin-left:auto;font-size:12px;display:flex;align-items:center;gap:4px;padding-right:8px">${icons.eye.replace("<svg", '<svg width="16" height="16"')}${count(p.views)}</span>
    </div>
  </article>`;
}

export function wireLifeCard(card, p) {
  watchVisible(card, (el, vis) => {
    const v = $("video", card);
    if (vis) { countView("life", p.id); if (v) v.play().catch(() => {}); } else if (v) v.pause();
  }, 0.5);
  $("[data-like]", card).addEventListener("click", async (e) => {
    try {
      const r = await api.post(`/life/posts/${p.id}/like`);
      e.currentTarget.classList.toggle("is-liked", r.liked);
      $('[data-n="likes"]', card).textContent = count(r.likes);
    } catch (er) { toast(er.message); }
  });
  $("[data-comment]", card).addEventListener("click", () =>
    openComments("life", p.id, (n, d) => {
      p.comments = n != null ? n : Math.max(0, p.comments + (d || 0));
      $('[data-n="comments"]', card).textContent = count(p.comments);
    }));
}

export { getMe };
