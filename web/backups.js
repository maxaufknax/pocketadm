/* PocketADM - backups of the apps: where they go, how old they are, and the
   way back to one. */
"use strict";

const EVERY = [["daily", "Every night"], ["weekly", "Every week (night to Sunday)"], ["off", "Only by hand"]];
const driveName = (d) => d.label || d.model || (d.mount === "/" ? "This server's own disk" : d.mount);
const backupState = { data: null, timer: null };

/* `app`: open the page of one app at once, by its id or one of its containers. */
async function openBackups(app = "") {
  const body = el("div", { class: "backups" }, skeletonRows(4));
  openModal("Backups", body);
  await loadBackups(body, app);
}

async function loadBackups(body, app = "") {
  clearTimeout(backupState.timer);
  try { backupState.data = await api("/app-backups"); }
  catch (e) { return body.replaceChildren(errorBox("The backups could not be loaded", e, () => loadBackups(body, app))); }
  if (!body.isConnected) return;
  paintBackups(body, app);
  // sizes are measured in the background the first time
  if (backupState.data.measuring) backupState.timer = setTimeout(() => body.isConnected && !body.dataset.busy && loadBackups(body, body.dataset.app || ""), 2500);
}

function paintBackups(body, app = "") {
  const d = backupState.data, one = app && (d.apps.find((a) => a.id === app || a.containers.includes(app)) || goneApps(d).find((a) => a.id === app));
  body.dataset.app = one ? one.id : "";
  $("#modal-title").textContent = one ? one.name : "Backups";
  if (one) return body.replaceChildren(...appBackupPage(body, one));
  if (!d.settings.target) return body.replaceChildren(...backupSetup(body, d));
  body.replaceChildren(...backupOverview(body, d));
}

/* Apps that are not on the server any more, but still have backups. */
function goneApps(d) {
  const out = new Map();
  for (const b of d.backups) {
    if (!d.apps.some((a) => a.id === b.app) && !out.has(b.app)) {
      out.set(b.app, { id: b.app, name: b.name, icon: b.icon, category: b.category, icon_names: [], containers: [], sources: [], gone: true, last_ok: b.time });
    }
  }
  return [...out.values()];
}

/* ------------------------------------------------------------ the first time */

function driveChoices(d, picked, onPick) {
  return el("fieldset", { class: "choices install-form" }, el("legend", {}, "Where to"), ...d.drives.map((x) => {
    const same = x.kind === "system";
    return el("label", { class: "choice" },
      el("input", { type: "radio", name: "drive", value: x.mount, ...(picked === x.mount ? { checked: "" } : {}), onchange: () => onPick(x.mount) }),
      el("span", {}, el("strong", {}, driveName(x)),
        el("span", { class: "muted" }, `${fmtBytes(x.free)} free` + (same ? " · Helps after a mistake or a bad update, not when the disk breaks"
          : x.external ? " · External drive" : x.kind === "network" ? " · Network drive" : ` · ${x.mount}`))));
  }), ...(d.unseen || []).map((x) => el("div", { class: "note" },
    `${x.label || x.mount} was connected after PocketADM started. Restart PocketADM once, then it shows up here.`)));
}

function backupSetup(body, d) {
  const rank = { external: 0, network: 1, data: 2, system: 3 };
  let target = [...d.drives].sort((a, b) => rank[a.kind] - rank[b.kind])[0]?.mount || "";
  const on = d.apps.filter((a) => a.on), size = on.reduce((n, a) => n + (a.size || 0), 0);
  const error = el("p", { class: "error hidden", role: "alert" });
  const start = async (btn) => {
    btn.disabled = true;
    try {
      await postJson("/app-backups/settings", { target, every: "daily", at: "03:00" });
      await loadBackups(body);
      toast("Backups are on. The first one runs tonight.", { kind: "good", action: { label: "Run it now", run: () => backUpNow() } });
    } catch (e) { error.textContent = e.message; error.classList.remove("hidden"); btn.disabled = false; }
  };
  return [
    el("p", {}, "PocketADM copies the data of your apps to another drive every night, checks each copy, and brings an app back to any of them with one tap."),
    el("p", { class: "muted" }, "An app pauses while it is copied, usually for a few seconds. Seven copies are kept."),
    d.drives.length ? driveChoices(d, target, (m) => { target = m; }) : el("div", { class: "note" }, "No drive was found that PocketADM can write to."),
    el("button", { class: "linkish", onclick: async () => {
      const r = await ask({ title: "Another folder", text: "The folder has to exist.", ok: "Use it", input: { value: target, placeholder: "/mnt/backup", label: "Folder on the server" } });
      if (r) { target = r.value; start(body.querySelector(".btn.primary.wide")); }
    } }, "Use another folder"),
    error,
    el("button", { class: "btn primary wide", ...(d.drives.length ? {} : { disabled: "" }), onclick: (e) => start(e.currentTarget) },
      `Back up ${plural(on.length, "app")} every night` + (size ? ` (${fmtBytes(size)})` : "")),
  ];
}

/* --------------------------------------------------------------- the overview */

function backupOverview(body, d) {
  const on = d.apps.filter((a) => a.on), late = 86400 * (d.settings.every === "weekly" ? 9 : 2);
  const drive = d.drives.filter((x) => (d.settings.target + "/").startsWith(x.mount.replace(/\/$/, "") + "/")).sort((a, b) => b.mount.length - a.mount.length)[0];
  const missing = on.filter((a) => a.error || !a.last_ok || (d.settings.every !== "off" && Date.now() / 1000 - a.last_ok > late));
  const last = Math.max(0, ...on.map((a) => a.last_ok || 0));
  const level = d.problem ? "crit" : !on.length || missing.length ? "warn" : "ok";
  const title = d.problem || (!on.length ? "No app is selected" : !last ? "Nothing is saved yet"
    : missing.length ? `${plural(missing.length, "app")} without a fresh backup` : `${plural(on.length, "app")} saved`);
  const facts = [last ? `last one ${timeAgo(last)}` : "", d.next ? `next one ${fmtSoon(d.next)}` : "only by hand", drive ? `on ${driveName(drive)}` : d.settings.target];
  const used = d.backups.reduce((n, b) => n + b.size, 0);
  const gone = goneApps(d);
  return [
    el("div", { class: "hero " + level }, el("span", { class: "hero-ico" }, ic(level === "ok" ? "check" : level === "warn" ? "alert-triangle" : "siren")),
      el("div", { class: "grow" }, el("div", { class: "hero-title" }, title), el("div", { class: "muted" }, facts.filter(Boolean).join(" · ")))),
    el("div", { class: "card-actions" },
      d.running ? el("button", { class: "btn primary iconled", onclick: () => jobModal(d.running.title, d.running.id, "", () => openBackups()) }, ic("refresh-cw"), " Watch the running one")
        : el("button", { class: "btn primary iconled", ...(d.problem || !on.length ? { disabled: "" } : {}), onclick: () => backUpNow() }, ic("archive"), " Back up now"),
      el("button", { class: "btn iconled", onclick: () => backupPlan(body) }, ic("settings"), " Plan")),
    el("div", { class: "bk-list" }, ...d.apps.map((a) => backupRow(body, a))),
    gone.length ? el("div", { class: "check-group-head" }, "Not on the server any more") : null,
    gone.length ? el("div", { class: "bk-list" }, ...gone.map((a) => backupRow(body, a))) : null,
    used ? el("p", { class: "muted" }, `${plural(d.backups.length, "backup")}, ${fmtBytes(used)}` + (drive ? `, ${fmtBytes(drive.free)} left on the drive` : "")) : null,
  ].filter(Boolean);
}

const fmtSoon = (t) => {
  const then = new Date(t * 1000), days = Math.round((new Date(then).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 864e5);
  const time = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return days <= 0 ? `today at ${time}` : days === 1 ? `tomorrow at ${time}` : `${then.toLocaleDateString([], { weekday: "long" })} at ${time}`;
};

function backupRow(body, a) {
  const text = a.gone ? `Last backup ${timeAgo(a.last_ok)}` : a.error && a.on ? a.error : a.last_ok ? `Saved ${timeAgo(a.last_ok)}` : a.on ? "Not saved yet" : "Not backed up";
  const size = a.size ? ` · ${fmtBytes(a.size)}` : "";
  const twin = backupState.data.apps.some((x) => x !== a && x.name === a.name) ? `${a.id} · ` : "";
  const box = a.gone ? null : el("input", { type: "checkbox", role: "switch", "aria-label": `Back up ${a.name}`, ...(a.on ? { checked: "" } : {}) });
  box?.addEventListener("change", async () => {
    a.on = box.checked;
    try { await postJson("/app-backups/choose", { app: a.id, on: a.on }); paintBackups(body); }
    catch (e) { a.on = box.checked = !box.checked; failed("Not changed", e); }
  });
  return el("div", { class: "bk-row" },
    el("button", { class: "card-open grow", onclick: () => paintBackups(body, a.id) },
      iconTile(a.icon, a.category, "sm", [a.name, ...(a.icon_names || [])].join(" ")),
      el("span", { class: "grow" }, el("span", { class: "card-title" }, a.name),
        el("span", { class: "card-sub wrap" + (a.error && a.on ? " bad" : "") }, twin + text + size))),
    box ? el("label", { class: "switch" }, box, el("span", { class: "slider" })) : svgIcon("chevron-right", "chev muted"));
}

function backUpNow(app = null) {
  const title = app ? `Back up ${app.name}` : "Back up all apps";
  postJson("/app-backups/run", { app: app ? app.id : "" }).then((r) =>
    jobModal(title, r.job_id, "You can close this, it goes on without you.", () => openBackups(app ? app.id : "")), (e) => failed("The backup did not start", e));
}

/* ----------------------------------------------------------------- the plan */

function backupPlan(body) {
  const d = backupState.data, s = { ...d.settings }, error = el("p", { class: "error hidden", role: "alert" });
  body.dataset.busy = "1";
  const select = (key, options) => el("select", { class: "select", onchange: (e) => { s[key] = e.target.value; } },
    ...options.map(([v, t]) => el("option", { value: v, ...(String(s[key]) === String(v) ? { selected: "" } : {}) }, t)));
  const onDrive = d.drives.some((x) => x.mount === s.target);
  const back = () => { delete body.dataset.busy; loadBackups(body); };
  body.replaceChildren(
    backLink("All backups", back),
    el("form", { class: "install-form", onsubmit: async (e) => {
      e.preventDefault();
      try { await postJson("/app-backups/settings", { ...s, keep: Number(s.keep) }); toast("Saved", { kind: "good" }); back(); }
      catch (err) { error.textContent = err.message; error.classList.remove("hidden"); }
    } },
    el("label", { class: "app-field" }, el("span", {}, "How often"), select("every", EVERY)),
    el("label", { class: "app-field" }, el("span", {}, "At (the server's time)"), el("input", { type: "time", value: s.at, onchange: (e) => { s.at = e.target.value; } })),
    el("label", { class: "app-field" }, el("span", {}, "Copies to keep of each app"), select("keep", [...new Set([3, 5, 7, 14, 30, 60, s.keep])].sort((a, b) => a - b).map((n) => [n, n]))),
    driveChoices(d, s.target, (m) => { s.target = m; folder.value = m; }),
    el("label", { class: "app-field" }, el("span", {}, onDrive ? "Or a folder of your own" : "Folder"), folderInput()),
    error,
    el("button", { class: "btn primary wide", type: "submit" }, "Save")));
  function folderInput() {
    return el("input", { id: "bk-folder", type: "text", value: s.target, autocapitalize: "off", spellcheck: "false", oninput: (e) => { s.target = e.target.value; } });
  }
  const folder = $("#bk-folder");
}

const backLink = (label, go) => el("button", { class: "btn small ghost iconled back-link", onclick: go }, ic("chevron-left"), " " + label);

/* ------------------------------------------------------------------- one app */

const WHY = { "before a restore": "Saved before a restore" };

function appBackupPage(body, a) {
  const d = backupState.data, mine = d.backups.filter((b) => b.app === a.id);
  const rows = mine.map((b) => el("div", { class: "bk-row" },
    el("span", { class: "grow bk-when" }, el("span", { class: "card-title" }, new Date(b.time * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })),
      el("span", { class: "card-sub" }, [timeAgo(b.time), fmtBytes(b.size), WHY[b.reason]].filter(Boolean).join(" · "))),
    el("button", { class: "btn small iconled", onclick: () => restoreBackup(a, b) }, ic("archive-restore"), " Restore"),
    el("button", { class: "file-kebab", "aria-label": "Delete this backup", title: "Delete", onclick: () => deleteBackup(body, a, b) }, ic("trash-2"))));
  const out = [backLink("All backups", () => paintBackups(body))];
  if (d.problem) out.push(el("div", { class: "note" }, d.problem));
  if (!a.gone) {
    out.push(el("div", { class: "card-actions" },
      el("button", { class: "btn primary iconled", ...(d.problem || !d.settings.target || !a.sources.some((x) => x.on) ? { disabled: "" } : {}), onclick: () => backUpNow(a) }, ic("archive"), " Back up now")));
    if (a.error) out.push(el("div", { class: "note" }, `The last try did not work: ${a.error}`));
  }
  out.push(el("div", { class: "check-group-head" }, "Backups"));
  out.push(rows.length ? el("div", { class: "bk-list" }, ...rows) : emptyBox("archive", "No backup yet", a.on ? "The next one is made by the plan, or right now with the button above." : "This app is not part of the plan."));
  if (a.sources.length) {
    out.push(el("div", { class: "check-group-head" }, "What is saved"), el("div", { class: "bk-list" }, ...a.sources.map((x) => sourceRow(a, x))));
  }
  return out;
}

function sourceRow(a, x) {
  const made = /^[0-9a-f]{64}$/.test(x.name);           // a volume Docker made up a name for
  const box = el("input", { type: "checkbox", role: "switch", "aria-label": `Save ${x.name}`, ...(x.on ? { checked: "" } : {}), ...(x.holds ? { disabled: "" } : {}) });
  box.addEventListener("change", async () => {
    x.on = box.checked;
    try { await postJson("/app-backups/choose", { app: a.id, source: x.key, take: x.on }); }
    catch (e) { x.on = box.checked = !box.checked; failed("Not changed", e); }
  });
  const size = x.size === null ? "" : (x.more ? "more than " : "") + fmtBytes(x.size);
  return el("div", { class: "bk-row" }, el("span", { class: "tile-icon sm" }, ic(x.type === "volume" ? "database" : "folder")),
    el("span", { class: "grow bk-when" }, el("span", { class: "card-title" }, made ? x.at : x.name),
      el("span", { class: "card-sub wrap" }, [size, x.note, made ? "unnamed volume" : x.at].filter(Boolean).join(" · "))),
    el("label", { class: "switch" }, box, el("span", { class: "slider" })));
}

async function restoreBackup(a, b) {
  const when = new Date(b.time * 1000).toLocaleString([], { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
  if (!(await sure(`Bring ${a.name} back to ${when}?`, a.gone
    ? "Its data is put back on the server. An app from the app store is installed again with it."
    : "Everything entered since then is replaced. The present state is saved first, so you can undo this.", "Restore", { icon: "archive-restore", danger: !a.gone }))) return;
  postJson("/app-backups/restore", { id: b.id }).then((r) =>
    jobModal(`Restore ${a.name}`, r.job_id, "You can close this, it goes on without you.", () => { refreshLive(); openBackups(a.id); }), (e) => failed("Not restored", e));
}

async function deleteBackup(body, a, b) {
  if (!(await sure("Delete this backup?", `${a.name}, ${new Date(b.time * 1000).toLocaleString()}. This cannot be undone.`, "Delete"))) return;
  try { await postJson("/app-backups/delete", { id: b.id }); await loadBackups(body, a.id); toast("Deleted", { kind: "good" }); }
  catch (e) { failed("Not deleted", e); }
}
