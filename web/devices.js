/* PocketADM - who is signed in, and signing a device out. */
"use strict";

const DEVICE_ICON = { phone: "smartphone", tablet: "smartphone", computer: "monitor" };
const DEVICE_VIA = { password: "with the password", pairing: "by QR code", sso: "single sign-on" };

async function loadDevices() {
  const box = $("#device-list");
  let list;
  try { list = (await api("/devices")).devices; }
  catch (e) {
    if (e.status === 404) return box.replaceChildren(el("p", { class: "muted" }, "Needs PocketADM 0.27 or newer on this server."));
    return box.replaceChildren(errorBox("The devices could not be loaded", e, loadDevices));
  }
  box.replaceChildren(...list.map(deviceRow));
  $("#revoke-sessions").classList.toggle("hidden", list.length < 2);
}

function deviceRow(d) {
  const facts = [d.current ? "this device" : d.online ? "connected right now" : d.last ? `last used ${timeAgo(d.last)}` : "",
                 d.ip, d.push ? "gets notifications" : ""].filter(Boolean).join(" · ");
  return el("div", { class: "mini-row device" },
    el("span", { class: "tile-icon sm " + (d.current ? "tint-1" : "tint-0") }, ic(DEVICE_ICON[d.kind] || "monitor")),
    el("div", { class: "grow" }, el("div", { class: "name" }, d.name), el("div", { class: "sub" }, facts),
      el("div", { class: "sub faint" }, `signed in ${timeAgo(d.created)}${DEVICE_VIA[d.via] ? " " + DEVICE_VIA[d.via] : ""}`)),
    el("button", { class: "file-kebab", "aria-label": `Rename ${d.name}`, onclick: () => renameDevice(d) }, ic("pen-line")),
    d.current ? null : el("button", { class: "btn small danger-ghost", onclick: () => endDevice(d) }, "Sign out"));
}

async function renameDevice(d) {
  const a = await ask({ title: "Name this device", ok: "Save", input: { value: d.name, placeholder: "e.g. Work laptop" } });
  if (!a) return;
  try { await api(`/devices/${d.id}`, { method: "PATCH", body: JSON.stringify({ name: a.value }) }); loadDevices(); }
  catch (e) { failed("Not renamed", e); }
}

async function endDevice(d) {
  if (!(await sure(`Sign out ${d.name}?`, "It is disconnected at once and has to sign in again" +
    (d.push ? ". It also stops getting notifications." : "."), "Sign out", { icon: "log-out" }))) return;
  try { await api(`/devices/${d.id}`, { method: "DELETE" }); toast(`${d.name} is signed out`, { kind: "good" }); }
  catch (e) { failed("Not signed out", e); }
  loadDevices();
}

$("#revoke-sessions").addEventListener("click", async function () {
  if (!(await sure("Sign out every other device?", "Phones, tablets and browsers have to sign in again. This one stays.",
    "Sign out all others", { icon: "log-out" }))) return;
  this.disabled = true;
  try {
    const r = await api("/settings/sessions/revoke", { method: "POST" });
    if (r.token) setActiveToken(r.token);
    toast("All other devices are signed out", { kind: "good" });
  } catch (e) { failed("Not signed out", e); }
  this.disabled = false;
  loadDevices();
});
