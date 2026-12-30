/* PocketADM - Health: what is out of date and what needs attention. */
"use strict";

/* ------------------------------------------------------------- updates */

async function loadUpdates(force = false) {
  const summary = $("#updates-summary"), again = $("#updates-refresh");
  summary.textContent = state.updates ? "checking again…" : "";
  again.disabled = true;
  if (!state.updates) $("#updates-list").replaceChildren(skeletonRows(4));
  try {
    const [r, snaps] = await Promise.all([api("/updates" + (force ? "?force=true" : "")),
      api("/snapshots").catch(() => ({ snapshots: state.snapshots || [] }))]);
    state.updates = r;
    state.snapshots = snaps.snapshots;
    renderUpdates();
  } catch (e) {
    summary.textContent = "";
    $("#updates-list").replaceChildren(errorBox("Updates could not be checked", e, () => loadUpdates(force)));
  }
  again.disabled = false;
}

const pendingUpdates = () => ((state.updates && state.updates.docker) || []).filter((u) => u.update_available && !u.ignored && !u.held);

function renderUpdates() {
  const r = state.updates;
  if (!r) return;
  const wrap = $("#updates-list"), docker = r.docker || [], avail = pendingUpdates();
  const held = docker.filter((u) => u.held && !u.ignored);
  const local = docker.filter((u) => u.local_build && !u.ignored && !u.update_available);
  const broken = docker.filter((u) => u.error && !u.ignored && !u.local_build);
  const fine = docker.filter((u) => !u.update_available && !u.ignored && !u.error && !u.held && !u.local_build);
  const ignored = docker.filter((u) => u.ignored);
  wrap.innerHTML = "";
  $("#updates-summary").textContent = avail.length ? `${avail.length} available` : "";
  updateHealthBadge();

  if (avail.length) {
    // several tags of the same app belong together
    const byRepo = new Map();
    for (const u of avail) byRepo.set(u.repo, [...(byRepo.get(u.repo) || []), u]);
    if (avail.length > 1) {
      wrap.append(el("div", { class: "card-actions", style: "margin:0 0 12px" },
        el("button", { class: "btn primary iconled", onclick: () => startUpdateAllJob(avail) },
          ic("arrow-up-circle"), ` Update all ${avail.length}`),
        askAiButton("I have these pending updates on my server: " +
          avail.map((u) => `${u.label} (${u.image}, priority ${u.priority})`).join(", ") +
          ". Which should I apply first and is anything risky?", "Anything risky?", "sparkles")));
    }
    wrap.append(el("div", { class: "cards", style: "margin-bottom:14px" }, ...[...byRepo.values()].map(updateCard)));
  } else {
    wrap.append(el("div", { class: "card calm" }, el("span", { class: "ok-ico" }, ic("check-circle-2")),
      el("div", {}, el("div", { class: "card-title" }, "All apps are up to date"),
        el("div", { class: "card-sub" }, "Checked every 30 minutes"))));
  }
  for (const u of held) wrap.append(heldCard(u));

  if (r.apt?.available && r.apt.packages.length) {
    const n = r.apt.packages.length;
    const rows = r.apt.packages.slice(0, 60).map((p) => el("div", { class: "mini-row" },
      el("span", { class: "mini-ico" }, ic("package")),
      el("div", { class: "grow" }, el("div", { class: "name" }, p.package),
        el("div", { class: "sub" }, `${p.current} → ${p.new}`)),
      el("button", { class: "btn small", "aria-label": `Explain ${p.package}`, onclick: () => explainUpdate(p.package, "apt") }, ic("sparkles"))));
    wrap.append(fold(`System packages (${n})`, el("div", {}, ...rows,
      el("div", { class: "card-actions", style: "margin-top:8px" },
        el("button", { class: "btn small iconled", onclick: async () => {
          if (!state.termTargets) await refreshTermTargets();
          openTerminalWithCommand("sudo apt update && sudo apt upgrade", hostShellTarget());
        } }, ic("terminal"), " Update in the terminal"),
        askAiButton(`My server has ${n} upgradable system packages (apt). ` +
          "Please update them for me and tell me if a reboot is needed.", "Update with AI")))));
  }
  const group = (title, list, hint) => list.length ? wrap.append(fold(`${title} (${list.length})`,
    el("div", {}, ...list.map(miniUpdateRow)), false, hint ? el("span", { class: "fold-hint" }, hint) : null)) : null;
  group("Up to date", fine);
  group("Built on this server", local, "nothing to download");
  group("Could not be checked", broken, "the registry did not answer");
  group("Ignored", ignored);
  const snaps = state.snapshots || [];
  if (snaps.length) {
    wrap.append(fold(`Restore points (${snaps.length})`, el("div", {}, ...snaps.map(snapshotRow)), false,
      el("span", { class: "fold-hint" }, "go back to the version before")));
  }
}

function versionLine(u) {
  if (u.latest_version && u.version && u.latest_version !== u.version) return `${u.version} → ${u.latest_version}`;
  if (u.rebuild) return "Same version, newer build";
  return u.version ? `New build · installed ${u.version}` : "New version available";
}

/* One decision per card: update. Everything else is one tap behind it. */
function updateCard(group) {
  const u = group[0], multi = group.length > 1;
  const open = () => multi ? openUpdateWays(u) : openUpdateDetail(u);
  const prio = u.priority === "high" ? el("span", { class: "prio high" }, "important")
    : u.priority === "low" ? null : el("span", { class: "prio medium" }, "recommended");
  const card = el("div", { class: "card upd-card" },
    el("div", { class: "card-row" },
      iconTile(u.icon, u.category, "", `${u.label} ${u.image}`),
      el("button", { class: "card-open grow", onclick: open },
        el("span", { class: "card-title" }, u.label, " ", prio),
        el("span", { class: "card-sub" }, multi ? `${group.length} versions of this app are running` : versionLine(u)),
        el("span", { class: "card-sub faint" }, (u.used_by || []).join(", "))),
      multi ? null : el("button", { class: "btn small primary", onclick: () => startUpdateJob(u) }, "Update"),
      el("button", { class: "file-kebab", "aria-label": `More for ${u.label}`, onclick: () => openUpdateWays(u) }, ic("more-horizontal"))));
  if (multi) {
    card.append(el("div", { style: "margin-top:8px" }, ...group.sort((a, b) => a.tag.localeCompare(b.tag)).map((g) =>
      el("div", { class: "mini-row" }, el("span", { class: "chip" }, g.tag),
        el("div", { class: "grow sub" }, g.used_by.join(", ")),
        el("button", { class: "btn small primary", onclick: () => startUpdateJob(g) }, "Update")))));
  }
  return card;
}

/* A version that did not start, or that somebody went back from. */
function heldCard(u) {
  return el("div", { class: "card upd-card held" }, el("div", { class: "card-row" },
    iconTile(u.icon, u.category, "", `${u.label} ${u.image}`),
    el("div", { class: "grow" }, el("div", { class: "card-title" }, u.label),
      el("div", { class: "card-sub wrap" }, "You went back from the newest version. " +
        "PocketADM offers the next one as soon as it is out.")),
    el("button", { class: "btn small", onclick: async function () {
      this.disabled = true;
      try { await postJson("/updates/offer-again", { image: u.image }); await loadUpdates(true); }
      catch (e) { failed("Not changed", e); this.disabled = false; }
    } }, "Offer it again")));
}

function snapshotRow(s) {
  const svc = state.updates?.docker?.find((u) => u.image === s.image);
  const names = s.containers.join(", ");
  return el("div", { class: "mini-row" },
    iconTile(svc?.icon || "camera", svc?.category || "Snapshot", "sm", `${svc?.label || ""} ${s.image}`),
    el("div", { class: "grow" },
      el("div", { class: "name" }, svc?.label || s.image),
      el("div", { class: "sub" }, [`from ${timeAgo(s.time)}`, names, s.size ? fmtBytes(s.size) : ""].filter(Boolean).join(" · "))),
    s.available === false ? el("span", { class: "muted" }, "image is gone")
      : el("button", { class: "btn small", onclick: () => rollbackSnapshot(s) }, "Go back"),
    el("button", { class: "file-kebab", "aria-label": "Delete this restore point", onclick: async () => {
      if (!(await sure("Delete this restore point?", "You can no longer go back to this version with one tap.", "Delete"))) return;
      await api(`/snapshots/${s.id}`, { method: "DELETE" }).catch((e) => failed("Not deleted", e));
      loadUpdates();
    } }, ic("x")));
}

async function rollbackSnapshot(s) {
  const names = s.containers.join(", ") || s.image;
  if (!(await sure(`Go back to the version from ${new Date(s.time * 1000).toLocaleString()}?`,
    `${names} restarts on the old version. Your data stays as it is now; an app that already changed ` +
    "its database for the new version may not start with the old one.", "Go back", { icon: "undo-2" }))) return;
  runJob(`Go back: ${names}`, api(`/snapshots/${s.id}/rollback`, { method: "POST" }), "Restarts on the version from before.");
}

/* Start something that answers with a job, and watch it. */
async function runJob(title, started, note, onDone, opts) {
  let r;
  try { r = await started; } catch (e) { return failed("Not started", e); }
  jobModal(title, r.job_id, note, onDone, opts);
}

function startUpdateJob(u) {
  runJob(`Update ${u.label}`, postJson("/updates/apply", { image: u.image, recreate: true }),
    "Downloads the new version, keeps a restore point and restarts " + (u.used_by || []).join(", ") + ".");
}

function startUpdateAllJob(list) {
  runJob(`Update ${plural(list.length, "app")}`, postJson("/updates/apply-all", { images: list.map((u) => u.image) }),
    "One after the other. You can lock your phone, the server carries on.");
}

function miniUpdateRow(u) {
  return el("div", { class: "mini-row" },
    iconTile(u.icon, u.category, "sm", `${u.label} ${u.image}`),
    el("button", { class: "card-open grow", onclick: () => openUpdateDetail(u) },
      el("span", { class: "name" }, u.label + (u.version ? ` ${u.version}` : "")),
      el("span", { class: "sub" }, u.image + (u.error ? " · " + u.error : ""))),
    u.ignored ? el("button", { class: "btn small", onclick: () => setIgnored(u, false) }, "Show again") : null);
}

async function setIgnored(u, ignored) {
  try { await postJson("/updates/ignore", { image: u.image, ignored }); }
  catch (e) { return failed("Not changed", e); }
  if (ignored) toast(`${u.label} is quiet now`, { action: { label: "Undo", run: () => setIgnored(u, false) } });
  loadUpdates();
}

/* A host login to run host-side work in, if this server has one. Compose and
   apt have to run on the host itself — our container shares the daemon, but
   relative paths in a compose file would resolve under /host and rewrite the
   stack's bind mounts. */
function hostShellTarget() {
  for (const g of (state.termTargets?.groups || [])) {
    for (const t of (g.targets || [])) {
      if (String(t.id || "").startsWith("host:")) {
        return { ctx: t.id, label: t.label || "host shell", icon: t.icon || "user-cog" };
      }
    }
  }
  return null;                       // e.g. running natively, or no /host mount
}

/* The terminal command that does this update by hand.

   The compose two-step is only offered when we have a *host* shell to run it
   in. Our own container shares the Docker daemon, so `docker compose` there
   would appear to work while resolving the stack's relative bind mounts under
   /host — quietly recreating containers with wrong paths. Without a host
   login we hand over the plain pull and say so. */
function updateCommandFor(u, cont, host) {
  if (host && cont && cont.compose_dir && cont.compose_service) {
    return `cd ${shellQuote(cont.compose_dir)} && docker compose pull ${shellQuote(cont.compose_service)}` +
           ` && docker compose up -d ${shellQuote(cont.compose_service)}`;
  }
  return `docker pull ${shellQuote(u.image)}`;
}

/* Three ways to do the same thing — the whole point of this app: a button, a
   real terminal, or the agent. Updates used to offer only the button. */
async function openUpdateWays(u) {
  const names = u.used_by || [];
  const cont = (state.containers || []).find((c) => names.includes(c.name));
  // targets are normally only fetched when the terminal picker opens; without
  // them we'd wrongly conclude "no host shell" and offer the weaker command
  if (!state.termTargets) await refreshTermTargets();
  const host = hostShellTarget();
  const composed = !!(host && cont && cont.compose_dir && cont.compose_service);
  const cmd = updateCommandFor(u, cont, host);
  const body = el("div", {});

  const pick = (icon, tint, title, sub, go) =>
    el("button", { class: "pick-row", onclick: () => { closeModal(); go(); } },
      el("span", { class: "tile-icon sm " + tint, "data-icon": icon }),
      el("div", { style: "flex:1;min-width:0" },
        el("div", { class: "card-title" }, title),
        el("div", { class: "card-sub" }, sub)));

  body.append(
    pick("arrow-up-circle", "tint-1", "Update it for me",
      "Keeps a restore point first. If the new version does not start, the old one comes back by itself.",
      () => startUpdateJob(u)),
    pick("terminal", "tint-2", "I'll do it in the terminal",
      composed
        ? `Opens ${host.label} with the compose pull + up ready. You press Enter.`
        : "Opens a shell with the pull ready — recreating the container is then up to you.",
      () => openTerminalWithCommand(cmd, composed ? host : null)),
    pick("sparkles", "tint-3", "Let the agent do it",
      "Hands it to Vibe with the image, the containers and the release notes as context.",
      () => {
        attachContext({
          kind: "update", label: u.label || u.image,
          text: `Update task on my server:\n` +
            `- image: ${u.image}${u.version ? " (installed " + u.version + ")" : ""}\n` +
            `- used by: ${names.join(", ") || "(unknown)"}\n` +
            (composed ? `- compose: project "${cont.compose_project}", service "${cont.compose_service}", dir ${cont.compose_dir}\n` : "") +
            `- priority: ${u.priority || "normal"}`,
        });
        openVibeWith(`Please update ${u.label || u.image} on my server. Check what changed first, ` +
          `tell me if anything looks risky, then do it and verify it came back healthy.`);
      }),
    pick("scroll-text", "tint-1", "What is new",
      "The release notes, and what they mean in plain words.", () => openUpdateDetail(u)),
    pick("bell-off", "tint-0", "Ignore updates of this app",
      "It moves to “Ignored” below, where you can bring it back.", () => setIgnored(u, true)),
  );
  openModal("Update " + (u.label || u.image), body);
  hydrateIcons(body);
}

/* Everything about one image: what's installed (version, build date, digest)
   and what upstream shipped since (latest GitHub releases with notes). */
async function openUpdateDetail(u) {
  const body = el("div", {}, skeletonRows(4));
  openModal(u.label, body);
  let d;
  try { d = await api("/updates/detail?image=" + encodeURIComponent(u.image)); }
  catch (e) { body.replaceChildren(errorBox("Nothing found out about this version", e, () => openUpdateDetail(u))); return; }
  body.innerHTML = "";

  const loc = d.local || {};
  const kpis = el("div", { class: "metric-kpis" });
  const kpi = (label, val) => val ? kpis.append(el("div", { class: "kpi" },
    el("b", {}, val), label)) : null;
  kpi("installed version", loc.version ? "v" + loc.version : (loc.tag ? "tag " + loc.tag : ""));
  kpi("image built", loc.created ? new Date(loc.created + "Z").toLocaleDateString() : "");
  kpi("status", u.update_available ? "update available" : "up to date");
  body.append(el("div", { class: "card-sub", style: "margin-bottom:6px" }, d.image), kpis);

  if (d.releases && d.releases.length) {
    body.append(el("div", { class: "check-group-head" }, "What changed upstream"));
    for (const r of d.releases) {
      const row = el("div", { class: "rel-row" },
        el("div", { class: "rel-head" },
          el("b", {}, r.name || r.tag),
          r.prerelease ? el("span", { class: "pill dim" }, "pre-release") : null,
          el("span", { class: "spacer" }),
          el("span", { class: "muted" }, r.date || "")));
      if (r.notes) row.append(el("div", { class: "rel-notes" }, r.notes));
      if (r.url) row.append(el("a", { class: "chip", href: r.url, target: "_blank",
        rel: "noopener", style: "margin-top:4px;display:inline-block" }, "full notes"));
      body.append(row);
    }
  } else {
    body.append(el("p", { class: "muted", style: "margin:10px 0" },
      "No public release notes found for this image. The AI can still look into it."));
  }

  const actions = el("div", { class: "card-actions", style: "margin-top:12px" });
  if (u.update_available) {
    actions.append(el("button", { class: "btn small primary iconled",
      onclick: () => { closeModal(); startUpdateJob(u); } }, ic("arrow-up-circle"), " Update now"));
  }
  actions.append(el("button", { class: "btn small ai iconled",
    onclick: () => explainUpdate(u.image, "docker") }, ic("sparkles"), " Explain with AI"));
  for (const [k, href] of Object.entries(d.links || {})) {
    actions.append(el("a", { class: "chip", href, target: "_blank", rel: "noopener" }, k));
  }
  body.append(actions);
}

$("#updates-refresh").addEventListener("click", () => loadUpdates(true));

async function explainUpdate(subject, kind) {
  openModal("AI explanation", el("div", { class: "thinking" }, "Researching " + subject));
  try {
    const r = await api("/updates/explain", {
      method: "POST",
      body: JSON.stringify({ subject, kind, lang: navigator.language }),
    });
    const wrap = el("div", {});
    wrap.append(mdDiv(r.explanation));
    wrap.append(el("div", { class: "card-actions", style: "margin-top:12px" },
      askAiButton(`About the pending update for "${subject}" on my server — ` +
        `the summary said:\n${r.explanation.slice(0, 900)}\n\n` +
        `I have follow-up questions / want help applying it safely.`, "Continue in chat")));
    setModalBody(wrap);
  } catch (e) {
    setModalBody(aiErrorBox("No explanation this time", e, () => explainUpdate(subject, kind)));
  }
}

/* -------------------------------------------------------------- checks */

async function loadChecks() {
  if (!state.report) $("#checks-list").replaceChildren(skeletonRows(5));
  try { renderReport(await api("/reports/latest")); }
  catch (e) {
    if (e.status === 404) return runChecks();       // a new install: look right away
    $("#checks-list").replaceChildren(errorBox("The checks could not be loaded", e, loadChecks));
  }
  const cfg = state.me?.report_config;
  $("#report-schedule-note").textContent = !cfg ? "" : cfg.auto
    ? `Runs by itself every ${cfg.interval_min >= 60 ? plural(cfg.interval_min / 60, "hour") : cfg.interval_min + " minutes"}. Change it in Settings → Automation.`
    : "Does not run by itself. Turn that on in Settings → Automation.";
}

async function runChecks() {
  const btn = $("#report-run");
  btn.disabled = true; btn.textContent = "Checking…";
  if (!state.report) $("#checks-list").replaceChildren(skeletonRows(5));
  try { renderReport(await api("/reports/run", { method: "POST" })); }
  catch (e) {
    if (state.report) failed("Not checked", e);
    else $("#checks-list").replaceChildren(errorBox("The server could not be checked", e, runChecks));
  }
  btn.disabled = false; btn.textContent = "Check now";
}

const STATUS_WORD = { ok: "fine", info: "good to know", warn: "look at this", crit: "fix this" };

function scoreRing(points, status) {
  const NS = "http://www.w3.org/2000/svg", len = 2 * Math.PI * 26;
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 64 64");
  for (const [cls, part] of [["ring-bg", 1], ["ring-fg", points / 100]]) {
    const c = document.createElementNS(NS, "circle");
    for (const [k, v] of Object.entries({ cx: 32, cy: 32, r: 26, class: cls, "stroke-dasharray": `${len * part} ${len}` })) c.setAttribute(k, v);
    svg.append(c);
  }
  return el("div", { class: "score-ring " + status, role: "img", "aria-label": `${points} of 100 points` }, svg, el("b", {}, String(points)));
}

function renderReport(r) {
  state.report = r;
  $("#report-time").textContent = timeAgo(r.time);
  const open = r.checks.filter((c) => c.status === "crit" || c.status === "warn");
  const infos = r.checks.filter((c) => c.status === "info" && !c.muted);
  const accepted = r.checks.filter((c) => c.muted), fine = r.checks.filter((c) => c.status === "ok");
  open.sort((a, b) => (a.status === "crit" ? 0 : 1) - (b.status === "crit" ? 0 : 1));

  const banner = $("#report-score");
  banner.className = "score-banner " + r.score;
  banner.replaceChildren(scoreRing(r.points ?? 0, r.score), el("div", { class: "grow" },
    el("b", {}, open.length ? `${plural(open.length, "thing")} ${open.length === 1 ? "needs" : "need"} your attention` : "Nothing needs your attention"),
    el("div", { class: "muted" }, [`${fine.length} of ${r.checks.length} checks are fine`,
      accepted.length ? `${accepted.length} accepted by you` : ""].filter(Boolean).join(" · "))));

  const list = $("#checks-list"), was = [...list.querySelectorAll(".fold")].map((f) => f.classList.contains("open"));
  list.replaceChildren(...open.map((c) => checkCard(c, true)));
  const more = (title, checks, i) => checks.length
    ? list.append(fold(`${title} (${checks.length})`, el("div", { class: "cards" }, ...checks.map((c) => checkCard(c, false))), !!was[i])) : null;
  more("Good to know", infos, 0);
  more("Fine", fine, 1);
  more("Accepted by you", accepted, 2);
  updateHealthBadge();
}

function checkCard(c, open) {
  const actions = (c.actions || []).map((a, i) => checkAction(c, a, open && i === 0)).filter(Boolean);
  const more = el("div", { class: "check-more" + (open ? "" : " hidden") },
    c.explain ? el("p", {}, c.explain) : null,
    c.details ? el("p", { class: "mono-ish" }, c.details) : null,
    c.recommendation ? el("div", { class: "check-rec iconled" }, ic("lightbulb"), " " + c.recommendation) : null,
    c.muted_note ? el("p", { class: "muted" }, `Your note: ${c.muted_note}`) : null,
    actions.length ? el("div", { class: "card-actions" }, ...actions) : null);
  return el("div", { class: "card check-card " + c.status },
    el("button", { class: "card-open check-head", "aria-expanded": String(open), onclick: function () {
      this.setAttribute("aria-expanded", String(!more.classList.toggle("hidden")));
    } },
      el("span", { class: "check-ico st-" + c.status }, ic(c.icon)),
      el("span", { class: "grow" }, el("span", { class: "card-title" }, c.title), el("span", { class: "card-sub wrap" }, c.summary)),
      el("span", { class: "check-status" }, STATUS_WORD[c.status])),
    more);
}

/* What the server offers for a finding, as a button. */
function checkAction(c, a, first) {
  const cls = "btn small" + (first && a.kind !== "assistant" && a.kind !== "mute" ? " primary" : "");
  const open = { updates: () => openHealth("updates"), containers: () => openApps("installed"), storage: openStorage, backups: () => openBackups(),
                 activity: () => openActivity("app"), security: () => { localStorage.setItem(SETTINGS_KEY, "security"); pushSettings(); } };
  if (a.kind === "open" && open[a.target]) return el("button", { class: cls, onclick: open[a.target] }, a.label);
  if (a.kind === "job") {
    return el("button", { class: cls, onclick: () => runJob(a.label, api("/maintenance/" + a.job.replace(/_/g, "-"), { method: "POST" }), "", runChecks) }, a.label);
  }
  if (a.kind === "copy") {
    return el("button", { class: cls, title: a.command, onclick: () => showCommand(a.label, a.command) }, a.label.replace(/^Copy/, "Show"));
  }
  if (a.kind === "assistant") return askAiButton(a.prompt, "Fix with AI", "sparkles");
  if (a.kind === "dismiss") {
    return el("button", { class: cls, onclick: async () => {
      try { for (const id of a.ids) await api(`/permissions/${id}/dismiss`, { method: "POST" }); runChecks(); }
      catch (e) { failed("Not dismissed", e); }
    } }, a.label);
  }
  if (a.kind === "mute" || a.kind === "unmute") {
    return el("button", { class: "btn small ghost", onclick: async () => {
      let note = "";
      if (a.kind === "mute") {
        const said = await ask({ title: `Accept “${c.title}”?`, ok: "Accept", icon: "check",
          text: "It stops counting against the score. PocketADM keeps checking it.",
          input: { label: "Why is it fine? (optional)", placeholder: "e.g. only reachable at home", check: () => "" } });
        if (!said) return;
        note = said.value;
      }
      try { renderReport(await postJson(`/reports/checks/${encodeURIComponent(c.id)}/mute`, { muted: a.kind === "mute", note })); }
      catch (e) { failed("Not changed", e); }
    } }, a.label);
  }
  return null;
}

/* A command is read before it is run, so it is shown before it is copied. */
function showCommand(title, command) {
  openModal(title, el("div", {},
    el("p", { class: "muted" }, "Run this on the server. The terminal opens with it already typed; it starts when you press Enter."),
    el("pre", {}, command),
    el("div", { class: "card-actions" },
      el("button", { class: "btn primary iconled", onclick: async () => {
        if (!state.termTargets) await refreshTermTargets();
        openTerminalWithCommand(command, hostShellTarget());
      } }, ic("terminal"), " Open in the terminal"),
      el("button", { class: "btn iconled", onclick: () => { navigator.clipboard?.writeText(command); toast("Copied"); } }, ic("copy"), " Copy"))));
}

$("#report-run").addEventListener("click", runChecks);

$("#report-analyze").addEventListener("click", async () => {
  openModal("AI analysis", el("div", { class: "thinking" }, "Reading the checks"));
  try {
    const r = await postJson("/reports/analyze", { lang: navigator.language });
    setModalBody(el("div", {}, mdDiv(r.analysis),
      el("div", { class: "card-actions", style: "margin-top:12px" },
        askAiButton("The AI analysis of my latest server health report said:\n" + r.analysis.slice(0, 1200) +
          "\n\nLet's work through the important points together, starting with the most critical one.", "Work through it in chat"))));
  } catch (e) { setModalBody(aiErrorBox("The analysis did not work", e, () => $("#report-analyze").click())); }
});

/* AI features without a key: say where to add one instead of "failed". */
function aiErrorBox(title, e, retry) {
  if (state.aiConfigured) return errorBox(title, e, retry);
  return emptyBox("sparkles", "No AI connected yet", "Use a subscription you already have, an API key, or a free model on this server.",
    el("button", { class: "btn primary small", onclick: () => {
      closeModal(); localStorage.setItem(SETTINGS_KEY, "ai"); pushSettings();
    } }, "Connect an AI"));
}

function updateHealthBadge() {
  const badge = $("#health-badge"), n = pendingUpdates().length + (state.report?.counts?.crit || 0);
  badge.textContent = n;
  badge.classList.toggle("hidden", n === 0);
}
