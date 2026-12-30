/* PocketADM - one box to reach everything: apps, pages, settings, containers,
   folders, and the assistant for whatever is left. Ctrl/Cmd+K, "/" or the
   magnifier. */
"use strict";

const palette = { box: null, items: [], at: 0 };
const RECENT_KEY = "pocketadm_palette";

function paletteItems() {
  const out = [], add = (kind, title, sub, icon, run, extra = {}) => out.push({ kind, title, sub, icon, run, ...extra });
  const settings = (id) => () => { localStorage.setItem(SETTINGS_KEY, id); pushSettings(); };

  for (const a of homeState.data?.apps || []) {
    add("Open", a.name, a.domain || `Port ${a.port}`, null, () => window.open(appUrl(a), "_blank", "noopener"), { tile: a, rank: 3 });
  }
  const pages = [
    ["Files", "Browse, edit, upload", "folder", () => openFiles(), "explorer folder documents"],
    ["Backups", "Copies of your apps, and restoring them", "archive", () => openBackups(), "restore save copy"],
    ["Drives", "What fills them", "hard-drive", openStorage, "disk storage space full"],
    ["Activity", "Everything that happened", "activity", () => openActivity(), "log history events"],
    ["Overview", "Domains, services, timers", "map", openInventory, "inventory cron systemd units"],
    ["Updates", "What can be updated", "arrow-up-circle", () => openHealth("updates"), "upgrade version"],
    ["Checks", "Security and health of the server", "shield-check", () => openHealth("checks"), "report score security"],
    ["Run the checks now", "", "refresh-cw", () => { openHealth("checks"); runChecks(); }, "scan"],
    ["Add an app", "The app store", "plus", () => openApps("store"), "install new store"],
    ["Containers", "What runs on the server", "box", () => openApps("installed"), "docker services"],
    ["Terminal", "A shell on the server", "terminal", () => showView("terminal"), "ssh console bash"],
    ["New chat", "Ask or instruct the assistant", "sparkles", () => { showView("vibe"); newChat(); }, "ai assistant"],
    ["Devices", "Where you are signed in", "smartphone", settings("security"), "sign out sessions login"],
    ["Password and 2FA", "", "key-round", settings("security"), "totp security"],
    ["Trash", "Deleted files", "trash-2", () => openTrash(), "restore undelete"],
  ];
  for (const [title, sub, icon, run, words] of pages) add("Go to", title, sub, icon, run, { words, rank: 2 });
  for (const g of SETTINGS_GROUPS) add("Settings", g.label, g.heads.slice(0, 3).join(", "), g.icon, settings(g.id), { words: "settings " + g.heads.join(" ").toLowerCase(), rank: 1 });

  for (const c of (state.containers || []).filter((x) => !x.helper)) {
    const name = c.display_name || c.name, words = `${c.name} ${c.image}`;
    add("Containers", name, `${c.state}${name === c.name ? "" : " · " + c.name}`, "box", () => showContainerDetail(c), { words, rank: 1 });
    add("Containers", `Logs of ${name}`, "", "file-text", () => showLogs(c), { words, more: true });
    if (c.state === "running") {
      add("Containers", `Restart ${name}`, "", "refresh-cw", async () => {
        if (!(await sure(`Restart ${name}?`, "It is not reachable for a moment.", "Restart", { danger: false }))) return;
        try { await api(`/containers/${c.id}/restart`, { method: "POST" }); toast(`${name} restarts`, { kind: "good" }); refreshLive(); }
        catch (e) { failed(`${name} was not restarted`, e); }
      }, { words, more: true });
    }
  }
  const inst = state.appsData?.installed || {};
  for (const a of state.appsData?.catalog || []) {
    if (!inst[a.id]) add("Install", a.name, a.tagline, null, () => openApp(a), { tile: { ...a, icon_names: [a.id] }, words: a.category, more: true });
  }
  return out;
}

/* How well an entry fits: every typed word has to appear somewhere; the start of
   a title beats the start of a word beats the middle. */
function paletteScore(item, words) {
  const title = item.title.toLowerCase(), all = `${title} ${item.sub || ""} ${item.words || ""}`.toLowerCase();
  let score = item.rank || 0;
  for (const w of words) {
    if (!all.includes(w)) return -1;
    score += title === w ? 60 : title.startsWith(w) ? 40 : title.includes(" " + w) ? 25 : title.includes(w) ? 12 : 4;
  }
  return score;
}

const paletteRecent = () => { try { return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"); } catch { return []; } };

function openPalette() {
  if (palette.box) return;
  const input = el("input", { type: "search", placeholder: "Search apps, pages, containers…", autocapitalize: "off", autocomplete: "off", spellcheck: "false",
    role: "combobox", "aria-expanded": "true", "aria-controls": "palette-list", "aria-label": "Search" });
  const list = el("div", { id: "palette-list", class: "palette-list", role: "listbox" });
  const box = palette.box = el("dialog", { class: "palette", "aria-label": "Search" },
    el("div", { class: "palette-head" }, ic("search"), input, el("button", { class: "btn small ghost", onclick: () => box.close() }, "Close")), list);
  const back = () => box.close();
  let items = paletteItems();

  const paint = () => {
    const q = input.value.trim(), words = q.toLowerCase().split(/\s+/).filter(Boolean);
    let hits;
    if (!words.length) {
      const recent = paletteRecent();
      const again = recent.map((id) => items.find((i) => i.kind + i.title === id)).filter(Boolean).map((i) => ({ ...i, kind: "Recent" }));
      hits = [...again, ...items.filter((i) => !i.more && i.kind !== "Containers" && i.kind !== "Settings" && !recent.includes(i.kind + i.title))].slice(0, 24);
    } else {
      hits = items.map((i) => [paletteScore(i, words), i]).filter(([s]) => s >= 0).sort((a, b) => b[0] - a[0]).slice(0, 30).map(([, i]) => i);
      if (/^[/~]/.test(q)) hits.unshift({ kind: "Files", title: q, sub: "Open this folder", icon: "folder", run: () => openFiles(q), once: true });
      hits.push({ kind: "Assistant", title: `Ask: ${q}`, sub: "Hand it to the assistant", icon: "sparkles", run: () => openVibeWith(q), once: true });
    }
    // the best hit's group comes first, its members stay together
    const groups = new Map();
    for (const h of hits) groups.set(h.kind, [...(groups.get(h.kind) || []), h]);
    palette.items = [...groups.values()].flat();
    list.replaceChildren(...[...groups].flatMap(([kind, rows]) => [el("div", { class: "check-group-head", role: "presentation" }, kind), ...rows.map(row)]));
    mark(0);
  };
  const row = (h) => {
    const n = palette.items.indexOf(h);
    return el("div", { class: "palette-row", role: "option", id: "palette-" + n, "aria-selected": "false", onclick: () => pick(n), onpointermove: () => palette.at !== n && mark(n, false) },
      h.tile ? iconTile(h.tile.icon, h.tile.category, "sm", [h.tile.name, ...(h.tile.icon_names || [])].join(" ")) : el("span", { class: "tile-icon sm" }, ic(h.icon)),
      el("span", { class: "grow" }, el("span", { class: "card-title" }, h.title), h.sub ? el("span", { class: "card-sub" }, h.sub) : null));
  };
  const mark = (n, scroll = true) => {
    list.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
    palette.at = n;
    const now = $("#palette-" + n);
    if (!now) return input.removeAttribute("aria-activedescendant");
    now.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", now.id);
    if (scroll) now.scrollIntoView({ block: "nearest" });
  };
  const pick = (n) => {
    const h = palette.items[n];
    if (!h) return;
    box.close();
    if (!h.once) {
      const kind = (items.find((i) => i.title === h.title && i.run === h.run) || h).kind;
      localStorage.setItem(RECENT_KEY, JSON.stringify([kind + h.title, ...paletteRecent().filter((x) => x !== kind + h.title)].slice(0, 5)));
    }
    if (modalOpen()) closeModal();
    h.run();
  };

  input.addEventListener("input", paint);
  input.addEventListener("keydown", (e) => {
    const n = palette.items.length;
    if (e.key === "ArrowDown") { e.preventDefault(); mark((palette.at + 1) % n); }
    else if (e.key === "ArrowUp") { e.preventDefault(); mark((palette.at - 1 + n) % n); }
    else if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); pick(palette.at); }
  });
  box.addEventListener("click", (e) => { if (e.target === box) box.close(); });
  box.addEventListener("close", () => { window.removeEventListener("popstate", back); box.remove(); palette.box = null; });
  window.addEventListener("popstate", back);
  document.body.append(box);
  box.showModal();
  paint();
  input.focus();

  // what was not loaded yet joins the list when it is there
  const late = [];
  if (!homeState.data) late.push(loadHome());
  if (!state.appsData) late.push(api("/apps").then((d) => { state.appsData = d; }).catch(() => {}));
  if (!state.containers?.length) late.push(api("/containers").then((d) => { state.containers = d; }).catch(() => {}));
  if (late.length) Promise.all(late).then(() => { if (palette.box === box) { items = paletteItems(); if (palette.at === 0) paint(); } });
}

document.addEventListener("keydown", (e) => {
  if ($("#app").classList.contains("hidden") || document.querySelector("dialog[open]")) return;
  const typing = e.target.closest?.("input, textarea, select, [contenteditable]"), shell = e.target.closest?.(".xterm");
  // Ctrl+K belongs to the shell while one has the focus
  if (e.key.toLowerCase() === "k" && (e.metaKey || (e.ctrlKey && !shell)) && !e.shiftKey && !e.altKey) { e.preventDefault(); openPalette(); }
  else if (e.key === "/" && !typing && !shell && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); openPalette(); }
});
$("#search-btn").addEventListener("click", openPalette);
$("#rail-search").addEventListener("click", openPalette);
$("#rail-search kbd").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K";
