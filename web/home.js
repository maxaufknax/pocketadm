/* PocketADM - Home: is everything fine, what needs a decision, and the way into
   every app on the server. Plus the two lists it leads to: activity and drives. */
"use strict";

const HOME_SEEN = "pocketadm_home_seen", HOME_QUIET = "pocketadm_home_quiet";
const homeState = { data: null, since: 0, loading: false, error: null };

/* The last visit ends when somebody has been away for a while; reopening the
   page a minute later must not wipe the news of the night. */
function lastVisit() {
  if (homeState.since) return homeState.since;
  const seen = JSON.parse(localStorage.getItem(HOME_SEEN) || "{}"), now = Date.now() / 1000;
  const key = servers.activeId || "local", mine = seen[key] || { from: now - 86400, last: 0 };
  if (now - mine.last > 1800 && mine.last) mine.from = mine.last;
  mine.last = now;
  seen[key] = mine;
  localStorage.setItem(HOME_SEEN, JSON.stringify(seen));
  homeState.since = mine.from;
  return mine.from;
}
function noteVisit() {
  const seen = JSON.parse(localStorage.getItem(HOME_SEEN) || "{}"), key = servers.activeId || "local";
  if (!seen[key]) return;
  seen[key].last = Date.now() / 1000;
  localStorage.setItem(HOME_SEEN, JSON.stringify(seen));
}

async function loadHome() {
  if (homeState.loading) return;
  homeState.loading = true;
  try {
    homeState.data = await api("/home?since=" + Math.floor(lastVisit()));
    homeState.error = null;
    noteVisit();
  } catch (e) { homeState.error = e; }
  homeState.loading = false;
  if (state.view === "home") renderHome();
}

const quietList = () => JSON.parse(localStorage.getItem(HOME_QUIET) || "[]");

function renderHome() {
  const box = $("#home-main"), h = homeState.data;
  if (!h) {
    // a server that predates /api/home (it is in the list of another one)
    if (homeState.error?.status === 404) return box.replaceChildren();
    return box.replaceChildren(homeState.error ? errorBox(homeState.error.offline ? "Your server does not answer" : "The overview did not load", homeState.error, loadHome) : skeletonRows(3));
  }
  const quiet = quietList(), open = h.attention.filter((a) => !quiet.includes(a.id));
  const parts = [homeHero(h, open)];
  if (open.length) parts.push(el("div", { class: "attention" }, ...open.map(attentionRow)));
  const hiddenNow = h.attention.length - open.length;
  if (hiddenNow) {
    parts.push(el("button", { class: "linkish quiet-note", onclick: () => { localStorage.removeItem(HOME_QUIET); renderHome(); } },
      `${plural(hiddenNow, "note")} put aside, show again`));
  }
  box.replaceChildren(...parts);
  renderHomeApps(h);
  renderHomeNews(h);
}

/* One sentence that answers why people open the app. */
function homeHero(h, open) {
  const crit = open.filter((a) => a.severity === "crit").length, warn = open.filter((a) => a.severity === "warn").length;
  const level = crit ? "crit" : warn ? "warn" : "ok";
  const title = crit ? (crit === 1 ? "Something needs you now" : `${crit} things need you now`)
    : warn ? (warn === 1 ? "One thing to look at" : `${warn} things to look at`) : "Everything is running";
  const facts = h.docker ? [`${h.running} of ${h.containers} containers up`] : ["Docker does not answer"];
  if (h.checked) facts.push(`checked ${timeAgo(h.checked)}`);
  return el("div", { class: "hero " + level }, el("span", { class: "hero-ico" }, ic(level === "ok" ? "check" : level === "warn" ? "alert-triangle" : "siren")),
    el("div", { class: "grow" }, el("div", { class: "hero-title" }, title), el("div", { class: "muted" }, facts.join(" · "))));
}

function attentionRow(a) {
  const run = () => attentionGo(a.action);
  return el("div", { class: "attn " + a.severity },
    el("span", { class: "attn-ico" }, ic(a.icon)),
    el("button", { class: "card-open grow", onclick: run }, el("span", { class: "card-title" }, a.title), el("span", { class: "card-sub wrap" }, a.text)),
    el("button", { class: "btn small" + (a.severity === "info" ? "" : " primary"), onclick: run }, a.action.label),
    el("button", { class: "file-kebab", "aria-label": `Put “${a.title}” aside`, title: "Put aside until it changes", onclick: () => {
      localStorage.setItem(HOME_QUIET, JSON.stringify([...quietList(), a.id].slice(-60)));
      renderHome();
      toast("Put aside until it changes", { action: { label: "Undo", run: () => {
        localStorage.setItem(HOME_QUIET, JSON.stringify(quietList().filter((x) => x !== a.id))); renderHome();
      } } });
    } }, ic("x")));
}

function attentionGo(act) {
  if (act.kind === "health") return openHealth(act.target);
  if (act.kind === "backups") return openBackups(act.target);
  if (act.kind === "usage") { openFiles(act.target); return showFolderUsage(act.target); }
  if (act.kind === "settings") { localStorage.setItem(SETTINGS_KEY, act.target); return pushSettings(); }
  if (act.kind === "chat") { showView("vibe"); return sendChat({ type: "open", id: act.target }); }
  if (act.kind === "app") return showAppContainer(act.container);
}

async function showAppContainer(id) {
  try { state.containers = await api("/containers"); } catch (e) { return failed("", e); }
  const c = state.containers.find((x) => x.id === id);
  c ? showContainerDetail(c) : openApps("installed");
}

/* The server went away, or is back. Said once, on top of every page, instead of
   by an error in every corner. */
function setOnline(on) {
  $("#conn-dot").className = "dot " + (on ? "ok" : "bad");
  $("#conn-dot").title = on ? "connected" : "not connected";
  const bar = $("#offline-bar");
  if (on) return bar?.remove();
  if (!bar) {
    $("#banners").prepend(el("div", { id: "offline-bar", class: "offline-bar", role: "alert" }, ic("wifi"),
      el("span", {}, "Your server does not answer. Trying again…"),
      el("button", { class: "linkish", onclick: refreshLive }, "Now")));
  }
}

/* ---------------------------------------------------- the apps to open */

const appUrl = (a) => a.url || (a.port ? `http://${serverHost()}:${a.port}` : "");

function renderHomeApps(h) {
  const box = $("#home-apps"), apps = h.apps.filter((a) => !a.hidden);
  if (!h.apps.length) {
    return box.replaceChildren(el("div", { class: "section-head" }, el("h2", {}, "Your apps")),
      el("div", { class: "card" }, emptyBox("blocks", "No apps yet", "Photos, films, passwords, notes: pick one and it runs on your own server in a minute.",
        el("button", { class: "btn primary small", onclick: () => openApps("store") }, "Choose an app"))));
  }
  box.replaceChildren(
    el("div", { class: "section-head" }, el("h2", {}, "Your apps"),
      el("div", { class: "row-inline" }, el("button", { class: "btn small ghost", onclick: editHomeApps }, "Edit"),
        el("button", { class: "btn small iconled", onclick: () => openApps("store") }, ic("plus"), " Add"))),
    el("div", { class: "app-grid" }, ...apps.map((a) => {
      const up = a.state === "running" || a.running === a.total;
      return el("a", { class: "app-tile" + (up ? "" : " down"), href: appUrl(a), target: "_blank", rel: "noopener",
        title: a.domain || `Port ${a.port}` },
        iconTile(a.icon, a.category, "", [a.name, ...(a.icon_names || [])].join(" ")),
        el("span", { class: "app-name" }, a.name),
        up ? null : el("span", { class: "app-down" }, a.running ? "partly down" : "stopped"));
    })));
}

function editHomeApps() {
  const h = homeState.data, hidden = new Set(h.apps.filter((a) => a.hidden).map((a) => a.id));
  openModal("Apps on Home", el("div", {},
    el("p", { class: "muted", style: "margin-bottom:10px" }, "Every app with a web page is listed. Switch off what you never open."),
    ...h.apps.map((a) => {
      const t = el("input", { type: "checkbox", "aria-label": a.name });
      t.checked = !a.hidden;
      t.addEventListener("change", async () => {
        t.checked ? hidden.delete(a.id) : hidden.add(a.id);
        a.hidden = !t.checked;
        renderHomeApps(h);
        try { await postJson("/home/apps", { hidden: [...hidden] }); } catch (e) { failed("Not saved", e); }
      });
      return el("label", { class: "mini-row pickable" }, iconTile(a.icon, a.category, "sm", a.name),
        el("span", { class: "grow" }, el("span", { class: "name" }, a.name), el("span", { class: "sub" }, a.domain || `Port ${a.port}`)), t);
    })));
}

/* ------------------------------------------------ since the last visit */

const SEVERITY_ICON = { ok: "check", info: "info", warn: "alert-triangle", crit: "siren" };
const EVENT_ICON = { containers: "box", security: "shield", system: "server", network: "globe", updates: "arrow-up-circle", app: "smartphone" };

function eventRow(e) {
  return el("div", { class: "event " + e.severity },
    el("span", { class: "event-ico" }, ic(e.severity === "warn" || e.severity === "crit" ? SEVERITY_ICON[e.severity] : EVENT_ICON[e.category] || "info")),
    el("div", { class: "grow" }, el("div", { class: "event-title" }, e.title, e.times > 1 ? el("span", { class: "muted" }, ` ${e.times}×`) : null),
      e.detail ? el("div", { class: "sub" }, e.detail) : null),
    el("time", { class: "muted", title: new Date(e.t * 1000).toLocaleString() }, timeAgo(e.t)));
}

function renderHomeNews(h) {
  const box = $("#home-news"), n = h.news;
  if (!n) return box.replaceChildren();
  const quietDay = !n.events.length;
  box.replaceChildren(
    el("div", { class: "section-head" }, el("h2", {}, "Since your last visit"),
      el("button", { class: "btn small ghost", onclick: () => openActivity() }, "All activity")),
    el("div", { class: "card event-card" },
      quietDay ? el("div", { class: "event" }, el("span", { class: "event-ico" }, ic("moon")),
        el("div", { class: "grow" }, el("div", { class: "event-title" }, "Nothing worth mentioning"),
          el("div", { class: "sub" }, n.total ? `${plural(n.total, "routine event")} since ${timeAgo(n.since)}` : "It was quiet")))
        : null,
      ...n.events.map(eventRow)));
}

/* Everything that happened, filterable, newest first. */
async function openActivity(category = "") {
  const list = el("div", { class: "event-list" }), chips = el("div", { class: "chips-row" }), more = el("div", {});
  openModal("Activity", el("div", {}, chips, list, more));
  $("#modal").classList.add("modal-tall");
  let cursor = 0, names = null;
  const load = async (fresh) => {
    if (fresh) { cursor = 0; list.replaceChildren(skeletonRows(6)); }
    more.replaceChildren();
    let r;
    try { r = await api(`/activity?limit=60&category=${category}` + (cursor ? `&before=${cursor}` : "")); }
    catch (e) { return list.replaceChildren(errorBox("The activity could not be loaded", e, () => load(true))); }
    if (!names) { names = r.categories; paintChips(); }
    if (fresh) list.replaceChildren();
    let day = list.lastElementChild?.dataset?.day || "";
    for (const e of r.events) {
      const d = new Date(e.t * 1000).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
      if (d !== day) { list.append(el("div", { class: "check-group-head" }, d)); day = d; }
      const row = eventRow(e);
      row.dataset.day = d;
      list.append(row);
    }
    cursor = r.cursor;
    if (!list.children.length) list.append(emptyBox("activity", "Nothing here yet", "Sign-ins, crashes, updates and more appear here as they happen."));
    if (cursor) more.append(el("button", { class: "btn wide", onclick: () => load(false) }, "Show older"));
  };
  const paintChips = () => chips.replaceChildren(...[["", "All"], ...Object.entries(names)].map(([k, label]) =>
    el("button", { class: "set-chip" + (k === category ? " active" : ""), onclick: () => { category = k; paintChips(); load(true); } }, label)));
  load(true);
}

/* -------------------------------------------------------------- drives */

async function openStorage() {
  const body = el("div", {}, skeletonRows(3));
  openModal("Drives", body);
  try {
    const { filesystems } = await api("/storage");
    body.replaceChildren(...filesystems.map((d) => el("button", { class: "drive", ...(d.browsable ? {} : { disabled: "" }), onclick: () => showFolderUsage(d.path) },
      el("span", { class: "drive-head" }, ic(d.external ? "disc" : d.kind === "network" ? "network" : "hard-drive"),
        el("b", {}, d.label || (d.mount === "/" ? "System" : d.mount)), el("span", { class: "spacer" }),
        el("span", { class: "muted" }, `${fmtBytes(d.free)} free of ${fmtBytes(d.total)}`)),
      el("span", { class: "bar" }, el("span", { class: d.percent > 85 ? "hot" : "", style: `width:${d.percent}%` })),
      el("span", { class: "muted" }, [d.model, d.mount, `${Math.round(d.percent)} % used`].filter(Boolean).join(" · ")))));
    if (!filesystems.length) body.append(emptyBox("hard-drive", "No drives found"));
  } catch (e) { body.replaceChildren(errorBox("The drives could not be read", e, openStorage)); }
}
