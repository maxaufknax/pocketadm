/* PocketADM - the base every script builds on: the list of servers, the shared
   state, talking to the API, building elements, formatting. Loaded first. */
"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

/* -------------------------------------------------- multi-server store */
/* PocketADM can talk to more than one server. Each record is
   { id, name, base, token, demo? } where base "" means "the instance that
   served this app" (relative URLs). The active server's token backs
   state.token, so every api()/wsUrl() call transparently targets it. */

const servers = {
  all: JSON.parse(localStorage.getItem("helmsman_servers") || "[]"),
  activeId: localStorage.getItem("helmsman_active") || "",
};

// migrate a pre-multi-server single token into a "local" record
(() => {
  const legacy = localStorage.getItem("helmsman_token");
  if (legacy && !servers.all.some((s) => s.id === "local")) {
    servers.all.unshift({ id: "local", name: "This server", base: "", token: legacy });
    if (!servers.activeId) servers.activeId = "local";
    localStorage.removeItem("helmsman_token");
    persistServers();
  }
})();

function persistServers() {
  localStorage.setItem("helmsman_servers", JSON.stringify(servers.all));
  localStorage.setItem("helmsman_active", servers.activeId);
}
function activeServer() {
  return servers.all.find((s) => s.id === servers.activeId) || servers.all[0] || null;
}
function apiBase() {
  const s = activeServer();
  return s && s.base ? s.base.replace(/\/+$/, "") : "";
}
function serverHost() {
  const s = activeServer();
  try { return s && s.base ? new URL(s.base).hostname : location.hostname; }
  catch { return location.hostname; }
}
function setActiveToken(token) {
  const s = activeServer();
  if (s) { s.token = token; persistServers(); }
}
function upsertLocalServer(token) {
  let s = servers.all.find((x) => x.id === "local");
  if (!s) { s = { id: "local", name: "This server", base: "", token }; servers.all.unshift(s); }
  else s.token = token;
  servers.activeId = "local";
  persistServers();
}
function addRemoteServer(base, token, name, demo) {
  base = base.replace(/\/+$/, "");
  let s = servers.all.find((x) => x.base === base);
  if (!s) { s = { id: "srv-" + Math.random().toString(36).slice(2, 8), base }; servers.all.push(s); }
  Object.assign(s, { token, name: name || s.name || base, demo: !!demo });
  servers.activeId = s.id;
  persistServers();
  return s;
}

const state = {
  view: "home",
  healthView: "updates",
  aiConfigured: false,
  me: null,
  chatWs: null,
  chatId: localStorage.getItem("helmsman_chat") || "",
  chatMode: "agent",
  chatModel: "",       // "provider|model"
  chatWorkdir: "",
  chatThinking: false,
  chatRunning: false,
  termWs: null,
  term: null,
  fitAddon: null,
  ctrlArmed: false,
  termContext: "local",
  termSessionId: "",       // server-side session this device is attached to
  termTitle: "",           // its human label (shown in the toolbar)
  termTargets: null,       // grouped picker data (cached)
  termFont: +(localStorage.getItem("pocketadm_term_font") || 13.5),
  termReconnect: null,     // pending auto-reconnect timer
  termWantOpen: false,     // did the user leave the terminal on purpose?
  dashTimer: null,
  streamEl: null,
  streamRaw: "",
  thinkEl: null,
  thinkRaw: "",
  containers: [],
  appsView: "installed",
  appsData: null,
  updates: null,
  svcGroup: localStorage.getItem("helmsman_svc_group") || "category", // category | stack | flat
  svcClosed: new Set(JSON.parse(localStorage.getItem("helmsman_svc_closed") || "[]")),
};

// token always reflects the active server, so callers stay server-agnostic
Object.defineProperty(state, "token", { get: () => activeServer()?.token || "" });

/* ---------------------------------------------------------- helpers */

async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(apiBase() + "/api" + path, {
      ...opts,
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + state.token,
        ...(opts.headers || {}),
      },
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    // the browser says "Failed to fetch"; nobody knows what that means
    const err = new Error("The server does not answer. Check your connection.");
    err.offline = true;
    throw err;
  }
  if (res.status === 401) { onAuthLost(); throw new Error("unauthorized"); }
  if (!res.ok) {
    let msg = res.statusText || `Error ${res.status}`;
    try {
      const d = (await res.json()).detail;
      msg = Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || msg;
    } catch {}
    const err = new Error(msg);
    err.status = res.status;
    err.code = res.headers.get("X-PocketADM-Code") || "";
    throw err;
  }
  return res.json();
}

// A WebSocket cannot carry an Authorization header, so its credential travels
// in the URL — and URLs land in reverse-proxy access logs. Instead of the
// 30-day token, connect with a single-use ticket that expires in seconds
// (POST /api/ws/ticket). Only a server that predates tickets (404/405 — an
// older box in the multi-server list) still gets the token itself.
async function wsUrl(path, params = {}) {
  const base = apiBase();
  let origin;
  if (base) {
    const u = new URL(base);
    origin = (u.protocol === "https:" ? "wss:" : "ws:") + "//" + u.host;
  } else {
    origin = (location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host;
  }
  const res = await fetch(base + "/api/ws/ticket", {
    method: "POST",
    headers: { Authorization: "Bearer " + state.token },
  });
  let cred;
  if (res.ok) {
    cred = { ticket: (await res.json()).ticket };
  } else if (res.status === 404 || res.status === 405) {
    cred = { token: state.token };
  } else if (res.status === 401) {
    onAuthLost();
    throw new Error("unauthorized");
  } else {
    throw new Error("could not open a live connection (" + res.status + ")");
  }
  const qs = new URLSearchParams({ ...cred, ...params });
  return `${origin}${path}?${qs}`;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c == null) continue;
    node.append(c.nodeType ? c : document.createTextNode(c));
  }
  return node;
}

const postJson = (path, body) => api(path, { method: "POST", body: JSON.stringify(body) });
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;

function fmtBytes(b) {
  if (!b && b !== 0) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
  return b.toFixed(b >= 100 || i === 0 ? 0 : 1) + " " + units[i];
}

function fmtRate(b) { return fmtBytes(b) + "/s"; }

function fmtUptime(s) {
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d > 0 ? `${d}d ${h}h` : h > 0 ? `${h}h ${m}m` : `${m}m`;
}

function fmtTokens(n) {
  return n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n);
}

function timeAgo(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " min ago";
  if (s < 129600) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " d ago";
}
