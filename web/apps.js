/* PocketADM - the app store: the list, one sheet per app, installing and
   taking away. */
"use strict";

const appsFilter = { q: "", cat: "all" };

async function loadApps() {
  const wrap = $("#app-list");
  if (!state.appsData) wrap.replaceChildren(skeletonRows(6));
  try {
    state.appsData = await api("/apps");
    renderApps();
  } catch (e) {
    if (!state.appsData || !wrap.querySelector(".apps-filter")) wrap.replaceChildren(errorBox("The app list did not load", e, loadApps));
    else failed("The app list is not up to date", e);
  }
}

function renderApps() {
  const wrap = $("#app-list"), data = state.appsData;
  if (!data) return;
  const { catalog, catalog_info: info } = data;
  const cats = [...new Set(catalog.map((a) => a.category))].sort();
  const chips = el("div", { class: "cat-chips" });
  const chip = (id, label) => el("button", { class: "cat-chip" + (appsFilter.cat === id ? " active" : ""), "aria-pressed": String(appsFilter.cat === id),
    onclick: (e) => {
      appsFilter.cat = id;
      for (const b of chips.children) { b.classList.toggle("active", b === e.currentTarget); b.setAttribute("aria-pressed", String(b === e.currentTarget)); }
      renderAppResults();
    } }, label);
  chips.append(chip("all", "All"), chip("installed", "Installed"), ...cats.map((c) => chip(c, c)));
  wrap.replaceChildren(
    el("div", { class: "apps-filter" },
      el("input", { class: "apps-search", type: "search", placeholder: `Search ${catalog.length} apps…`, "aria-label": "Search apps",
        value: appsFilter.q, autocapitalize: "off", oninput: (e) => { appsFilter.q = e.target.value; renderAppResults(); } }), chips),
    el("div", { id: "app-results" }));
  if (info?.error) {
    wrap.append(el("div", { class: "note" }, `The online catalog did not answer (${info.error}). You see the apps that come with PocketADM. `,
      el("button", { class: "linkish", onclick: refreshCatalog }, "Try again")));
  }
  renderAppResults();
}

async function refreshCatalog() {
  try { await api("/apps/catalog/refresh", { method: "POST" }); await loadApps(); }
  catch (e) { failed("Catalog not refreshed", e); }
}

function renderAppResults() {
  const box = $("#app-results");
  if (!box) return;
  const { catalog, installed } = state.appsData, q = appsFilter.q.trim().toLowerCase(), cat = appsFilter.cat;
  const hits = catalog.filter((a) => (!q || [a.name, a.tagline, a.description, a.category, a.id].some((s) => (s || "").toLowerCase().includes(q)))
    && (cat === "all" || (cat === "installed" ? installed[a.id] : a.category === cat)));
  box.replaceChildren();
  if (!hits.length) {
    return box.append(cat === "installed" && !q
      ? emptyBox("blocks", "Nothing installed yet", "Pick an app from the list and it runs on your own server in a minute.")
      : emptyBox("search", "No app matches", "It may still run on your server: the assistant can set up almost anything that comes as a container.",
        q ? el("button", { class: "btn small iconled", onclick: () => openVibeWith(`Please set up "${appsFilter.q.trim()}" on my server as a clean docker compose project. ` +
          "Before you start, ask me what is worth deciding.") }, ic("sparkles"), ` Set up “${appsFilter.q.trim()}” with AI`) : null));
  }
  const group = (title, apps) => apps.length && box.append(el("div", { class: "check-group-head" }, title),
    el("div", { class: "store-list" }, ...apps.map(storeRow)));
  group("On this server", hits.filter((a) => installed[a.id]));
  const byCat = Map.groupBy ? Map.groupBy(hits.filter((a) => !installed[a.id]), (a) => a.category)
    : hits.filter((a) => !installed[a.id]).reduce((m, a) => m.set(a.category, [...(m.get(a.category) || []), a]), new Map());
  for (const [name, apps] of [...byCat].sort((a, b) => b[1].length - a[1].length)) group(name, apps);
}

function storeRow(app) {
  const inst = state.appsData.installed[app.id];
  return el("button", { class: "store-row", onclick: () => openApp(app) },
    iconTile(app.icon, app.category, "", `${app.name} ${app.id}`),
    el("span", { class: "grow" }, el("span", { class: "card-title" }, app.name), el("span", { class: "card-sub wrap" }, app.tagline || app.description)),
    inst ? el("span", { class: "pill " + (inst.running ? "ok" : "crit") }, inst.running ? "running" : "stopped")
      : app.kept_data ? el("span", { class: "pill dim" }, "data kept") : null,
    svgIcon("chevron-right", "chev muted"));
}

/* ------------------------------------------------------- one app's sheet */

const appAddress = (inst) => inst?.url || (inst?.port ? `http://${serverHost()}:${inst.port}` : "");

/* `form`: straight to its settings, also when it is installed. */
function openApp(app, { form = false } = {}) {
  const inst = state.appsData?.installed?.[app.id];
  const body = el("div", { class: "app-sheet" },
    el("div", { class: "app-hero" }, iconTile(app.icon, app.category, "lg", `${app.name} ${app.id}`),
      el("div", { class: "grow" }, el("div", { class: "hero-title" }, app.name), el("div", { class: "muted" }, app.tagline || app.category)),
      inst ? el("span", { class: "pill " + (inst.running ? "ok" : "crit") }, inst.running ? "running" : "stopped") : null));
  if (form && inst) body.append(installForm(app, inst));
  else if (inst) body.append(installedPart(app, inst), aboutApp(app));
  else body.append(aboutApp(app), installForm(app, null));
  openModal(form && inst ? `${app.name}: settings` : app.name, body);
}

function aboutApp(app) {
  const links = el("div", { class: "card-actions" });
  if (app.website) links.append(el("a", { class: "chip", href: app.website, target: "_blank", rel: "noopener" }, "Website"));
  if (app.docs) links.append(el("a", { class: "chip", href: app.docs, target: "_blank", rel: "noopener" }, "Manual"));
  for (const c of app.clients || []) links.append(el("a", { class: "chip iconled", href: c.url, target: "_blank", rel: "noopener" }, ic("smartphone"), " " + c.name));
  return el("div", { class: "app-about" }, el("p", {}, app.description), app.why ? el("p", { class: "muted" }, app.why) : null, links);
}

function installedPart(app, inst) {
  const url = appAddress(inst), ours = inst.source === "helmsman";
  const box = el("div", {});
  box.append(el("div", { class: "card-actions app-main-actions" },
    url ? el("a", { class: "btn primary iconled", href: url, target: "_blank", rel: "noopener" }, ic("external-link"), " Open") : null,
    el("button", { class: "btn iconled", onclick: () => { closeModal(); openServiceForApp(inst); } }, ic("layout-grid"), " Containers"),
    el("button", { class: "btn iconled", onclick: () => openPublish(mainContainer(app, inst), app.name) }, ic("globe"), " Address"),
    el("button", { class: "btn iconled", onclick: () => openBackups(inst.containers[0]) }, ic("archive"), " Backups"),
    ours ? el("button", { class: "btn iconled", onclick: () => openApp(app, { form: true }) }, ic("settings"), " Settings") : null));
  if (!url && inst.running) {
    box.append(el("div", { class: "note" }, "Only the server itself can open this app right now. ",
      ours ? el("button", { class: "linkish", onclick: () => openApp(app, { form: true }) }, "Open it to your network") : null));
  }
  if (!ours) box.append(el("p", { class: "muted" }, `Set up outside PocketADM (${inst.containers.join(", ")}), so its settings stay where they are. Updates work from Health.`));
  box.append(el("div", { class: "card-actions" },
    askAiButton(`Tell me about "${app.name}" running on my server (containers: ${inst.containers.join(", ")}). ` +
      "How is it doing, is it configured well?"),
    ours ? el("button", { class: "btn small danger-ghost iconled", onclick: () => uninstallApp(app) }, ic("trash-2"), " Uninstall") : null));
  return box;
}

/* The container with the app's page, among its database and helpers. */
const mainContainer = (app, inst) => inst.main || inst.containers[0];

/* ----------------------------------------------------------- installing */

function installForm(app, inst) {
  const host = state.appsData.host || {}, inputs = {}, hints = {};
  const field = (f) => {
    const input = el("input", { type: "text", value: f.default, autocapitalize: "off", autocomplete: "off", spellcheck: "false",
      ...(f.key.endsWith("PORT") ? { inputmode: "numeric" } : {}) });
    inputs[f.key] = input;
    const row = el("div", { class: "field-row" }, input);
    if (f.secret) {
      row.append(el("button", { type: "button", class: "btn small", "aria-label": `Copy ${f.label}`,
        onclick: () => { navigator.clipboard?.writeText(input.value); toast("Copied"); } }, ic("copy")));
    }
    hints[f.key] = el("span", { class: "hint error hidden", role: "alert" });
    return el("label", { class: "app-field" }, el("span", {}, f.label), row, hints[f.key]);
  };
  // a password for the app's own database is nothing to decide about
  const inner = (f) => /^(DB|REDIS|JWT|APP)_/.test(f.key) && f.secret;
  const fields = app.fields || [], main = fields.filter((f) => !inner(f)), rest = fields.filter(inner);

  const form = el("form", { class: "install-form", onsubmit: (e) => { e.preventDefault(); send(); } });
  if (app.kept_data) {
    form.append(el("div", { class: "note good" }, el("strong", {}, "Your data is still here. "),
      "Install it again and everything is as you left it. ",
      el("button", { type: "button", class: "linkish", onclick: () => deleteKeptData(app) }, "Delete the old data")));
  }
  form.append(...main.map(field));

  let access = app.access || (host.public ? "server" : "network");
  if (inputs.PORT) {
    const choice = (id, title, text) => el("label", { class: "choice" },
      el("input", { type: "radio", name: "access", value: id, ...(access === id ? { checked: "" } : {}), onchange: () => { access = id; } }),
      el("span", {}, el("strong", {}, title), el("span", { class: "muted" }, text)));
    form.append(el("fieldset", { class: "choices" }, el("legend", {}, "Who can open it"),
      choice("network", host.public ? "Everybody on the internet" : "Everybody in your network",
        host.public ? "This server has a public address. The app is reachable without encryption, protected only by its own login."
          : "Phones, computers and TVs at home, at the server's address."),
      choice("server", "Only this server", "For a reverse proxy or a domain in front of it.")));
  }
  if (rest.length) form.append(el("details", { class: "more" }, el("summary", {}, "Advanced"), ...rest.map(field)));

  const error = el("p", { class: "error hidden", role: "alert" });
  const btn = el("button", { class: "btn primary wide", type: "submit" }, inst ? "Save and restart" : `Install ${app.name}`);
  form.append(error, btn);
  if (!inst) {
    form.append(el("button", { type: "button", class: "btn wide ai iconled", onclick: () => setUpWithAi(app, inputs) },
      ic("sparkles"), " Let the assistant set it up"));
  }

  async function send() {
    const values = Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.value]));
    for (const h of [error, ...Object.values(hints)]) h.classList.add("hidden");
    btn.disabled = true;
    try {
      const r = await postJson(`/apps/${app.id}/install`, { values, access: inputs.PORT ? access : "", follow: true });
      jobModal(inst ? `Change ${app.name}` : `Install ${app.name}`, r.job_id, "You can close this, it goes on without you.",
        () => { state.appsData = null; loadApps(); refreshLive(); },
        { success: () => afterInstall(app, values, access),
          fix: `Installing "${app.name}" from the PocketADM app store failed. PocketADM cleaned up afterwards. Its compose template is in the app catalog. ` +
            "Please find the cause and help me get it running." });
    } catch (e) {
      const [, key, free] = (e.code || "").match(/^port:(\w+):(\d+)$/) || [];
      if (key && hints[key]) {
        hints[key].replaceChildren(e.message + " ", el("button", { type: "button", class: "linkish",
          onclick: () => { inputs[key].value = free; hints[key].classList.add("hidden"); } }, `Use ${free}`));
        hints[key].classList.remove("hidden");
        inputs[key].closest("details")?.setAttribute("open", "");
        inputs[key].focus();
      } else { error.textContent = e.message; error.classList.remove("hidden"); }
      btn.disabled = false;
    }
  }
  return form;
}

function afterInstall(app, values, access) {
  const box = el("div", { class: "job-success" });
  for (const f of (app.fields || []).filter((x) => x.secret && !/^DB_/.test(x.key))) {
    box.append(el("div", { class: "secret-row" }, el("span", { class: "muted" }, f.label), el("code", {}, values[f.key]),
      el("button", { class: "btn small", "aria-label": "Copy", onclick: () => { navigator.clipboard?.writeText(values[f.key]); toast("Copied"); } }, ic("copy"))));
  }
  if (values.PORT && access === "server") {
    box.append(el("button", { class: "btn wide iconled", onclick: async () => {
      try { state.appsData = await api("/apps"); } catch (e) { return failed("", e); }
      const inst = state.appsData.installed[app.id];
      if (inst) openPublish(mainContainer(app, inst), app.name);
    } }, ic("globe"), " Give it an address"));
  }
  if (values.PORT && access === "network") {
    box.append(el("a", { class: "btn primary wide", href: `http://${serverHost()}:${values.PORT}`, target: "_blank", rel: "noopener" }, `Open ${app.name}`));
  }
  return box;
}

function setUpWithAi(app, inputs) {
  const values = Object.entries(inputs).filter(([k]) => !/PASSWORD|SECRET|TOKEN/.test(k)).map(([k, i]) => `${k}=${i.value}`).join(", ");
  openVibeWith(`Please install "${app.name}" on my server and set it up properly.\n` +
    `About the app: ${app.tagline || ""} — ${app.description}\n` +
    (values ? `My preferred settings so far: ${values}.\n` : "") +
    "Before installing, ask me briefly about anything worth deciding (port, storage location, domain, backups, admin account). " +
    "Then install it as a clean docker compose project and verify it runs.");
}

/* ---------------------------------------------------------- taking away */

async function uninstallApp(app) {
  const r = await ask({ title: `Uninstall ${app.name}?`, text: "The app stops and its containers are removed. Its data stays on the server, so you can install it again later.",
    ok: "Uninstall", danger: true, icon: "trash-2", check: { label: "Also delete its data. This cannot be undone.", value: false } });
  if (!r) return;
  if (r.checked && !(await reallyDeleteData(app))) return;
  await takeAway(app, r.checked, r.checked ? `${app.name} and its data are gone` : `${app.name} is uninstalled, its data is kept`);
}

const reallyDeleteData = (app) => ask({ title: `Delete all data of ${app.name}?`,
  text: `Everything you stored in ${app.name} is deleted for good. Type its name to confirm.`, ok: "Delete for good", danger: true,
  input: { placeholder: app.name, label: "Name of the app", check: (v) => v.toLowerCase() === app.name.toLowerCase() ? "" : `Please type “${app.name}”.` } });

async function deleteKeptData(app) {
  if (await reallyDeleteData(app)) await takeAway(app, true, `The old data of ${app.name} is gone`);
}

async function takeAway(app, withData, done) {
  toast(`Removing ${app.name}…`, { ms: 60000 });
  try {
    await api(`/apps/${app.id}/uninstall${withData ? "?remove_data=true" : ""}`, { method: "POST" });
    toast(done, { kind: "good" });
    closeModal();
  } catch (e) { failed(`${app.name} was not removed`, e); }
  loadApps();
  refreshLive();
}
