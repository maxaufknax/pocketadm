/* PocketADM - the pieces every page uses: messages, questions, the sheet, and
   the way back. Loaded before app.js; the scripts share one global scope. */
"use strict";

/* ------------------------------------------------------------ messages */

/* One line at the bottom. With `action` it stays longer and can be answered
   ("Deleted - Undo"). Errors are red, stay longer and are read out at once. */
let toastTimer = null;
function toast(msg, { kind = "", action = null, ms = 0 } = {}) {
  let t = $("#toast");
  if (!t) { t = el("div", { id: "toast", class: "toast", role: "status" }); document.body.append(t); }
  clearTimeout(toastTimer);
  const hide = () => t.classList.remove("show");
  t.className = "toast" + (kind ? " " + kind : "") + (action ? " has-action" : "");
  t.setAttribute("aria-live", kind === "bad" ? "assertive" : "polite");
  t.textContent = "";
  if (kind) t.append(ic(kind === "bad" ? "alert-triangle" : "check"));
  t.append(el("span", {}, String(msg)));
  if (action) {
    t.append(el("button", { onclick: () => { hide(); action.run(); } }, action.label));
  } else {
    t.onclick = hide;
  }
  // a dialog lives above everything, so the message has to move in with it
  (document.querySelector("dialog[open]") || document.body).append(t);
  void t.offsetWidth;
  t.classList.add("show");
  toastTimer = setTimeout(hide, ms || (action ? 8000 : kind === "bad" ? 6000 : 2600));
}

/* What went wrong, in one sentence: "Could not delete - the drive is read-only". */
function failed(what, e) {
  if (e && e.message === "unauthorized") return;       // already on the way to sign-in
  const why = e && e.message ? String(e.message) : "";
  hap("warning");
  toast(why ? (what ? `${what}: ${why}` : why) : what, { kind: "bad" });
}

/* ----------------------------------------------------------- questions */

/* The app's own dialog instead of the browser's. Resolves to null when it was
   dismissed, otherwise to { value, checked }. */
function ask({ title, text = "", ok = "OK", cancel = "Cancel", danger = false,
               icon = "", input = null, check = null }) {
  return new Promise((resolve) => {
    const id = "ask-" + Math.random().toString(36).slice(2, 8);
    const box = el("dialog", { class: "ask" + (danger ? " danger" : ""), "aria-labelledby": id });
    const error = el("p", { class: "error hidden", role: "alert" });
    const field = input && el("input", {
      type: input.type || "text", value: input.value || "", placeholder: input.placeholder || "",
      autocomplete: input.type === "password" ? "current-password" : "off",
      autocapitalize: "off", spellcheck: "false", "aria-label": input.label || title });
    const tick = check && el("input", { type: "checkbox" });
    if (tick) tick.checked = !!check.value;
    const send = el("button", { type: "submit", class: "btn " + (danger ? "danger-solid" : "primary") }, ok);
    let answer = null;
    box.append(el("form", { method: "dialog", onsubmit: (e) => {
        const value = field ? field.value.trim() : "";
        const wrong = field && (input.check ? input.check(value) : value ? "" : "This cannot be empty.");
        if (wrong) {
          e.preventDefault();
          error.textContent = wrong; error.classList.remove("hidden"); field.focus();
          return;
        }
        answer = { value, checked: tick ? tick.checked : false };
      } },
      el("div", { class: "ask-head" },
        icon || danger ? el("span", { class: "ask-icon" }, ic(icon || "alert-triangle")) : null,
        el("h3", { id }, title)),
      text ? el("div", { class: "ask-text" }, text) : null,
      field ? el("label", { class: "ask-field" }, input.label ? el("span", {}, input.label) : null, field) : null,
      error,
      tick ? el("label", { class: "switch-row" }, tick, el("span", {}, check.label)) : null,
      el("div", { class: "ask-actions" },
        cancel ? el("button", { type: "button", class: "btn", onclick: () => box.close() }, cancel) : null,
        send)));
    box.addEventListener("click", (e) => { if (e.target === box) box.close(); });
    box.addEventListener("close", () => {
      const t = $("#toast");
      if (t && box.contains(t)) document.body.append(t);
      box.remove();
      resolve(answer);
    });
    document.body.append(box);
    box.showModal();
    if (field) {
      field.focus();
      // a file name is selected without its extension: that is the part people change
      const dot = input.stem ? field.value.lastIndexOf(".") : -1;
      field.setSelectionRange(0, dot > 0 ? dot : field.value.length);
    } else if (danger) {
      box.querySelector(".ask-actions .btn")?.focus();  // Enter must not delete
    } else {
      send.focus();
    }
  });
}

/* Yes or no. The button says what happens, not "OK". */
async function sure(title, text, ok, opts = {}) {
  return !!(await ask({ title, text, ok, danger: true, ...opts }));
}

/* ----------------------------------------------------------- the sheet */

const sheet = { before: null, guard: null };

function openModal(title, bodyNode, { guard = null } = {}) {
  const box = $("#modal"), wasOpen = !box.classList.contains("hidden");
  if (!wasOpen) sheet.before = document.activeElement;
  sheet.guard = guard;
  $("#modal-title").textContent = title;
  setModalBody(bodyNode);
  box.classList.remove("hidden");
  if (!wasOpen) {
    nav.layer();
    // Keyboard users continue inside the sheet; a field that wants the focus
    // takes it itself afterwards. Not on touch: it would open the keyboard.
    $("#modal .modal-box").focus({ preventScroll: true });
  }
}

function setModalBody(node) {
  const body = $("#modal-body");
  body.innerHTML = "";
  body.append(node);
}

function modalOpen() { return !$("#modal").classList.contains("hidden"); }

function closeModal() {
  const box = $("#modal");
  if (!modalOpen()) return;
  box.classList.add("hidden");
  box.classList.remove("modal-tall", "modal-wide");
  sheet.guard = null;
  nav.layerClosed();
  // Anything holding a device open while it is on screen (the pairing
  // scanner's camera) has to hear about *every* way out, not just the X.
  window.dispatchEvent(new Event("pocketadm-modal-closed"));
  if (sheet.before && sheet.before.isConnected) sheet.before.focus({ preventScroll: true });
  sheet.before = null;
}

/* Closing by hand (X, Esc, tap outside, back). A sheet with unsaved work can
   object: its guard answers whether it may close. */
async function dismissModal() {
  if (sheet.guard && !(await sheet.guard())) return false;
  closeModal();
  return true;
}

function initSheet() {
  $("#modal-close").addEventListener("click", dismissModal);
  // only when the press also began outside: selecting text in a field and
  // letting go next to the sheet is not a wish to close it
  let pressed = null;
  $("#modal").addEventListener("pointerdown", (e) => { pressed = e.target; });
  $("#modal").addEventListener("click", (e) => {
    if (e.target.id === "modal" && pressed === e.target) dismissModal();
  });
  document.addEventListener("keydown", (e) => {
    if (!modalOpen() || document.querySelector("dialog[open]")) return;
    if (e.key === "Escape" && !e.defaultPrevented) { e.preventDefault(); dismissModal(); return; }
    if (e.key !== "Tab") return;
    const stops = [...$("#modal").querySelectorAll(
      'button, a[href], input, select, textarea, summary, [tabindex="0"]')]
      .filter((n) => !n.disabled && n.offsetParent !== null);
    if (!stops.length) return;
    const first = stops[0], last = stops[stops.length - 1], here = document.activeElement;
    if (!$("#modal").contains(here)) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && (here === first || here.classList.contains("modal-box"))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && here === last) { e.preventDefault(); first.focus(); }
  });
}

/* ------------------------------------------------------- the way back */

/* Every page has an address (#/health/checks), so the browser's back button,
   Android's back gesture, a reload and a bookmark all do what they should.
   An open sheet is one step of its own: back closes it.

   Closing a sheet by hand leaves its history entry behind as a copy of the
   page under it. Such a copy is reused by the next step, and skipped when
   somebody goes back over it. */
const nav = {
  quiet: false,          // the page is changing because of back/forward
  skip: false,           // this step back was ours, the page is already right
  here: { view: "", sub: "" },
  show: null,            // (view, sub) => void, set by app.js
  parse(hash) {
    const [view = "", ...rest] = (hash || "").replace(/^#\/?/, "").split("/");
    return { view: decodeURIComponent(view), sub: rest.map(decodeURIComponent).join("/") };
  },
  hash(view, sub) {
    return "#/" + encodeURIComponent(view) + (sub ? "/" + sub.replace(/^\//, "").split("/").map(encodeURIComponent).join("/") : "");
  },
  /* Called whenever a page is shown. `replace`: same step, other detail. */
  at(view, sub = "", { replace = false } = {}) {
    this.here = { view, sub };
    if (this.quiet) return;
    const now = history.state || {}, next = { view, sub, from: now.view || "" };
    if (now.view === view && (now.sub || "") === sub && !now.layer) return;
    const same = replace || now.copy || !now.view;
    if (now.copy && now.view !== view) next.from = now.view;
    else if (same) next.from = now.from || "";
    history[same ? "replaceState" : "pushState"](next, "", this.hash(view, sub));
  },
  layer() {
    const now = history.state || {};
    if (!now.view || now.layer || this.quiet) return;
    history[now.copy ? "replaceState" : "pushState"]({ view: now.view, sub: now.sub, from: now.from, layer: true }, "");
  },
  layerClosed() {
    const now = history.state || {};
    if (now.layer) history.replaceState({ view: now.view, sub: now.sub, from: now.from, copy: true }, "");
  },
  /* Go back if the page before this one is `view`; says whether it does. */
  up(view) {
    const now = history.state || {};
    if (now.from !== view || now.layer || now.copy) return false;
    this.skip = true;
    history.back();
    return true;
  },
  back(e) {
    if (this.skip) { this.skip = false; return; }
    const to = e.state || this.parse(location.hash);
    const here = this.here;
    // an address typed or opened from a bookmark: a step like any other
    if (!e.state) history.replaceState({ ...to, from: here.view }, "");
    if (modalOpen()) {
      const guard = sheet.guard;
      if (guard) {
        // stay until the question is answered
        history.pushState({ ...here, layer: true }, "", this.hash(here.view, here.sub));
        dismissModal();
        return;
      }
      closeModal();
      if (to.view === here.view && (to.sub || "") === (here.sub || "")) return;
    } else if (to.copy || (to.view === here.view && (to.sub || "") === (here.sub || ""))) {
      history.back();
      return;
    }
    if (!to.view || !this.show) return;
    this.quiet = true;
    try { this.show(to.view, to.sub || ""); } finally { this.quiet = false; }
  },
};
window.addEventListener("popstate", (e) => nav.back(e));

/* ----------------------------------------- loading, empty, went wrong */

/* Grey shapes where the content will be: the page does not jump when it is
   there, and a slow server does not look like an empty one. */
function skeletonRows(n = 4) {
  const box = el("div", { class: "skeleton", role: "status", "aria-label": "Loading" });
  for (let i = 0; i < n; i++) {
    box.append(el("div", { class: "sk-row" }, el("span", { class: "sk-ico" }),
      el("span", { class: "sk-line", style: `width:${[62, 44, 70, 52, 38, 58][i % 6]}%` })));
  }
  return box;
}

function emptyBox(icon, title, text = "", ...actions) {
  return el("div", { class: "empty-box" }, el("span", { class: "empty-ico" }, ic(icon)),
    el("div", { class: "empty-title" }, title),
    text ? el("div", { class: "muted" }, text) : null,
    actions.length ? el("div", { class: "card-actions" }, ...actions) : null);
}

function errorBox(title, e, retry, ...actions) {
  return el("div", { class: "empty-box bad", role: "alert" },
    el("span", { class: "empty-ico" }, ic(e && e.offline ? "wifi" : "alert-triangle")),
    el("div", { class: "empty-title" }, title),
    el("div", { class: "muted" }, (e && e.message) || ""),
    el("div", { class: "card-actions" },
      retry ? el("button", { class: "btn small iconled", onclick: retry }, ic("refresh-cw"), " Try again") : null, ...actions));
}
