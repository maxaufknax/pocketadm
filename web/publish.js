/* PocketADM - an address of its own for an app: a domain with a certificate,
   through the reverse proxy the server has. */
"use strict";

async function openPublish(container, name) {
  const body = el("div", { class: "publish" }, skeletonRows(3));
  openModal(`Address for ${name}`, body);
  await loadPublish(body, container, name);
}

async function loadPublish(body, container, name) {
  let d;
  try { d = await api("/publish?container=" + encodeURIComponent(container)); }
  catch (e) { return body.replaceChildren(errorBox("This did not load", e, () => loadPublish(body, container, name))); }
  const again = () => loadPublish(body, container, name);
  const have = d.target.domains.map((x) => el("div", { class: "bk-row" }, el("span", { class: "tile-icon sm" }, ic("globe")),
    el("a", { class: "grow card-title", href: "https://" + x, target: "_blank", rel: "noopener" }, x),
    el("button", { class: "file-kebab", "aria-label": `Remove ${x}`, title: "Remove", onclick: () => unpublish(x, name, again) }, ic("trash-2"))));
  body.replaceChildren(...[have.length ? el("div", { class: "bk-list" }, ...have) : null,
    ...({ login: proxyLogin, setup: proxySetup, manual: proxyByHand }[d.proxy.needs] || publishForm)(d, name, again)].filter(Boolean));
}

async function unpublish(domain, name, again) {
  if (!(await sure(`Remove ${domain}?`, `${name} keeps running, but is not reachable at this address any more.`, "Remove"))) return;
  try { await postJson("/publish/remove", { domain }); toast(`${domain} is removed`, { kind: "good" }); again(); refreshLive(); }
  catch (e) { failed("Not removed", e); }
}

function publishForm(d, name, again) {
  const t = d.target, base = d.bases[0] || "";
  const first = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const domain = el("input", { type: "text", inputmode: "url", autocapitalize: "off", autocomplete: "off", spellcheck: "false",
    placeholder: `${first || "app"}.example.com`, value: base && !t.domains.length ? `${first}.${base}` : "" });
  const port = el("input", { type: "text", inputmode: "numeric", value: t.port || "", placeholder: "80" });
  const status = el("p", { class: "dns muted", role: "status" }), error = el("p", { class: "error hidden", role: "alert" });
  const btn = el("button", { class: "btn primary wide", type: "submit" }, "Publish");
  let timer = null, asked = 0;
  const check = async () => {
    const n = ++asked, value = domain.value.trim();
    status.className = "dns muted";
    if (!value) { status.textContent = ""; return; }
    status.textContent = "Looking where it leads…";
    try {
      const r = await postJson("/publish/check", { domain: value });
      if (n !== asked) return;
      status.className = "dns " + (r.ok ? "good" : r.ok === false || !r.resolves ? "bad" : "muted");
      status.replaceChildren(ic(r.ok ? "check" : r.ok === false || !r.resolves ? "alert-triangle" : "info"), " " + r.text);
      status.dataset.state = r.ok ? "ok" : r.resolves ? "other" : "none";
    } catch (e) { if (n === asked) { status.textContent = value.includes(".") ? e.message : ""; status.dataset.state = ""; } }
  };
  domain.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(check, 500); });
  if (domain.value) check();
  const publish = async (e) => {
    e.preventDefault();
    error.classList.add("hidden");
    if (status.dataset.state === "none" && !(await sure("Publish it anyway?", "The domain does not lead to this server yet. Without that, no certificate can be issued.", "Publish", { danger: false }))) return;
    btn.disabled = true;
    try {
      const r = await postJson("/publish", { domain: domain.value, container: t.container, port: Number(port.value) || 0, app: name });
      const host = domain.value.trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "").toLowerCase();
      jobModal(`Publish ${name}`, r.job_id, "", () => { state.appsData = null; refreshLive(); if (state.view === "apps") loadApps(); },
        { success: () => el("div", { class: "job-success" }, el("a", { class: "btn primary wide", href: "https://" + host, target: "_blank", rel: "noopener" }, `Open ${host}`)),
          fix: `Publishing "${name}" at ${host} from PocketADM failed. Please check the DNS entry, ports 80 and 443 and the reverse proxy (${d.proxy.name}), and help me fix it.` });
    } catch (err) { error.textContent = err.message; error.classList.remove("hidden"); btn.disabled = false; }
  };
  return [el("form", { class: "install-form", onsubmit: publish },
    el("label", { class: "app-field" }, el("span", {}, "Domain"), domain, status),
    el("div", { class: "note" }, `Everybody on the internet can then open ${name}'s sign-in page. Make sure it has one, with a strong password.`),
    el("details", { class: "more", ...(t.port ? {} : { open: "" }) }, el("summary", {}, "Advanced"),
      el("label", { class: "app-field" }, el("span", {}, `Port inside the container${t.ports.length > 1 ? ` (${t.ports.join(", ")})` : ""}`), port),
      el("p", { class: "muted" }, `Goes through ${d.proxy.name}. The certificate comes from Let's Encrypt and is renewed by itself.`),
      d.proxy.kind === "npm" ? el("button", { type: "button", class: "linkish", onclick: async () => {
        try { await postJson("/publish/logout", {}); again(); } catch (e) { failed("", e); }
      } }, "Disconnect Nginx Proxy Manager") : null),
    error, btn)];
}

function proxyLogin(d, name, again) {
  const email = el("input", { type: "email", autocomplete: "username", required: "" }), password = el("input", { type: "password", autocomplete: "current-password", required: "" });
  const code = el("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "8" });
  const codeRow = el("label", { class: "app-field hidden" }, el("span", {}, "Code from your authenticator app"), code);
  const error = el("p", { class: "error hidden", role: "alert" }), btn = el("button", { class: "btn primary wide", type: "submit" }, "Connect");
  return [el("p", {}, "Your domains are managed by Nginx Proxy Manager. Sign in to it once, and PocketADM can add addresses for you."),
    el("form", { class: "install-form", onsubmit: async (e) => {
      e.preventDefault();
      btn.disabled = true; error.classList.add("hidden");
      try { await postJson("/publish/login", { email: email.value, password: password.value, code: code.value }); again(); }
      catch (err) {
        if (err.code === "code" && codeRow.classList.contains("hidden")) { codeRow.classList.remove("hidden"); code.focus(); }
        else { error.textContent = err.message; error.classList.remove("hidden"); }
        btn.disabled = false;
      }
    } },
    el("label", { class: "app-field" }, el("span", {}, "E-mail"), email), el("label", { class: "app-field" }, el("span", {}, "Password"), password), codeRow,
    el("p", { class: "muted" }, "The password is not stored, only a pass for this server that you can take back."), error, btn)];
}

function proxySetup(d, name, again) {
  return [el("p", {}, "This server has no reverse proxy yet: the program that receives a domain and passes it on to the right app."),
    el("p", { class: "muted" }, "PocketADM can set up Caddy for you. It uses ports 80 and 443 and gets the certificates by itself. At home, both ports have to be forwarded to this server in the router."),
    el("button", { class: "btn primary wide", onclick: async (e) => {
      e.currentTarget.disabled = true;
      try { jobModal("Set up Caddy", (await postJson("/publish/setup", {})).job_id, "", () => openPublish(d.target.container, name)); }
      catch (err) { failed("Not set up", err); again(); }
    } }, "Set up Caddy")];
}

function proxyByHand(d, name) {
  const t = d.target, addr = `${t.container}:${t.port || 80}`;
  const text = { caddy: `app.example.com {\n\treverse_proxy ${addr}\n}`,
    traefik: "labels:\n  - traefik.enable=true\n  - traefik.http.routers.app.rule=Host(`app.example.com`)\n" +
      `  - traefik.http.routers.app.tls.certresolver=letsencrypt\n  - traefik.http.services.app.loadbalancer.server.port=${t.port || 80}` }[d.proxy.kind]
    || `server {\n  server_name app.example.com;\n  location / {\n    proxy_pass http://127.0.0.1:${t.port || 80};\n    proxy_set_header Host $host;\n    proxy_set_header X-Forwarded-Proto $scheme;\n  }\n}`;
  return [el("p", {}, `This server uses ${d.proxy.name}, which PocketADM does not change by itself. This is what belongs into its settings:`),
    el("pre", { class: "codeblock" }, text),
    el("div", { class: "card-actions" }, el("button", { class: "btn iconled", onclick: () => { navigator.clipboard?.writeText(text); toast("Copied"); } }, ic("copy"), " Copy"),
      askAiButton(`Please give my app "${name}" (container ${t.container}, port ${t.port}) a domain with HTTPS through the reverse proxy that runs on this server (${d.proxy.name}). ` +
        "Ask me for the domain, show me the change before you make it, and check that it works.", "Let the assistant do it", "sparkles"))];
}
