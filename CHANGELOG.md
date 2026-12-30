# Changelog

All notable changes to PocketADM. Versions are the app version reported at
`/api/info` and shown in *Settings → About*.

## v0.27.0 — Backups, your own domains, and a Home that says what needs you

**Backups of your apps.** Pick a drive, and every night PocketADM copies the data of your apps to
it: volumes and folders, together with the compose file and settings. An app stands still while it
is copied, so a database in the copy opens again; the copy is read back from the drive before it
counts. *Home → Backups* shows what is saved, what is not and why, and brings an app back to any of
those states. The present state is saved first, so a restore can be undone. An app that is gone from
the server is installed again with its data. An unplugged drive is noticed instead of filling the
system disk, and a failed backup is a push notification. The backups are plain folders with
`tar.gz` files: readable without PocketADM.

**An address of its own for an app.** *Publish* gives an app a domain with a certificate in one
step, through the Nginx Proxy Manager you already run, or through a Caddy that PocketADM sets up on
a server without a reverse proxy. It says in plain words whether the domain leads to your server,
uses a wildcard certificate if there is one, and leaves nothing behind when it does not work.

**Home answers why you opened the app.** Does everything run, and does something need you? Each
finding has the button that deals with it. Below that every app with a web page, one tap away, and
what happened since your last visit. `Ctrl`/`Cmd`+`K` (or the magnifier) finds apps, pages,
containers, settings and folders.

**The app store shows what it does.** Installs are followed live. An app that does not start leaves
nothing behind, and an app that ran before runs again. A port in use is named together with a free
one, passwords are generated instead of coming from the public list, and you choose whether the
network or only the server can open the app. Uninstalling asks about the data.

**Files with a trash.** Deleted files can be brought back for 30 days. Whole files are edited
whatever their size, uploads show their progress and replace a file only once they arrived, large
downloads no longer pass through the browser's memory.

**Every device has its own sign-in.** *Settings → Security* lists the signed-in devices; ending one
ends its chats, terminals and notifications too. A 2FA code works once, and a stranger guessing
passwords through your reverse proxy no longer locks you out.

**Updates that cannot break an app.** The old container is only removed once the new one stays up;
otherwise it is put back, and the job shows what the new version had to say. Start commands,
environment, fixed addresses, unnamed volumes and shared networks survive an update. PocketADM can
update itself.

**A web app that behaves like one.** Every page has an address, so back, forward, reload and
bookmarks work. Every page has a loading and an error state. PocketADM's own dialogs replace the
browser's. The first page is there at once: it used to wait for the list of AI models.

**Fixes worth knowing about.**
- A full disk while settings were being saved could reset them, and with them two-factor sign-in.
- Deleting or moving a link acted on the folder it points to.
- An upload that broke off replaced the original with the part that had arrived.
- The editor cut off files over 512 KB.
- "Remove unused images" deleted the restore points of updates.
- Health reported "keys only" for SSH servers that allow passwords through `sshd_config.d`.
- One phone that had gone to sleep held up the assistant on every device.
- An integration's key is no longer sent to wherever a redirect points.
- The public demo showed visitors the addresses of other visitors in its activity log.

**When you update.** `docker-compose.yml` mounts the server's files with `rslave`, so that a drive
plugged in later is seen without a restart. Should Docker refuse this ("not a shared mount"), set
`HOST_PROPAGATION=rprivate` in `.env`; the installer does it by itself. Devices stay signed in.
The API is unchanged for the iPhone app; new features are listed in `/api/me`.

## v0.26.1 — A watch you can believe · an update list that settles down

**The watch states facts, not guesses.** Every round now starts from what PocketADM already
knows for sure: which public sites answer (checked every five minutes from the server through
the internet, the way visitors reach them) and how long the certificates they actually serve
still last, what each pending update really is (a new version, or the same version rebuilt),
which host packages wait and whether unattended upgrades will install them anyway, and whether
the host waits for a reboot. The prompt adds what is normal on a Linux server (a oneshot service
that ran and ended, weekly rebuilds of official images, renewal errors for certificates no site
serves) and asks for times in the user's own time zone; commands the watch runs print that time
zone too. A message naming a CVE that appears nowhere in what the watch read is held back.

**No more of the same message under a new name.** Topic keys are compared by meaning
(`updates-pending` and `docker-image-updates-pending` are one topic; so are all certificate,
backup and dynamic-DNS stories), a state that does not change is mentioned at most twice a week,
and a round always ends in a decision — after twelve looks the watch has to make up its mind.

**Outages are noticed, and so is their end.** A public site that fails twice in a row becomes a
warning the watch investigates; when it answers again after an outage the user was told about,
a short all-clear follows ("studgo.de is reachable again – it was down for 18 minutes"). The
watch can also send an all-clear itself for something it reported (`resolves`). New setting
`watch.sites` picks the sites; by default the reverse proxy's TLS sites are checked.

**The update list settles down.** A rebuilt image with an unchanged version is offered once the
installed image is 30 days old, never carries the security badge and ranks low; each update
knows since when it waits (`pending_since`). Two images of the same software are named by their
containers ("Redis (authentik-redis)"). Images built on the server are recognised again under
Docker's containerd image store, where they carry a digest too (they showed "registry check
failed"), and an inherited Ubuntu release label ("24.04") is no longer taken for the app's
version. Host package updates come from the host's own apt (they came from the container's,
which never had any), with the security updates among them, unattended upgrades and a pending
reboot — which the health check now sees through `/run` (the `/var/run` link pointed into the
container).

**Fixes.** GLM and Magistral on Mistral's API stream typed chunks; the watch and the assistant
read them instead of failing. Cached prompt tokens on OpenAI-compatible APIs are priced once,
at the cache rate (they were counted at full price and again as cache reads).

## v0.26.0 — The server at a glance · an assistant that knows it · notes · attachments · themes

**The server at a glance.** `GET /api/inventory` finds what an admin keeps in their head, on any
server: the domains and the service each leads to (read from the reverse proxy that is actually
running — Nginx Proxy Manager's database, a Caddyfile, Traefik labels, nginx sites), the systemd
services and timers someone set up (plus SSH, Docker, the firewall and other infrastructure, and
anything that failed) with their state and next run, cron jobs, compose stacks with their
folders, and the drives. `GET /api/system/units/{unit}` shows a unit with its journal,
`POST /api/system/units/{unit}/{start|stop|restart|enable|disable}` acts on it (audited).

**An assistant that knows the server.** It reads PocketADM's own records instead of guessing:
the new `pocketadm` tool answers "did my updates go well?" from the update runs, their jobs (now
kept after a restart) and the state of the updated services; "why is the disk filling up?" from
the metrics history with its trend and the biggest jumps; and covers activity, audit, health,
storage and the watch. The server map now lists domains, systemd units, timers, cron and drives.
The system prompt says PocketADM, asks for evidence before "it worked", and names how host
services are handled. Commands the assistant runs on the host share the host's processes now,
so `systemctl` and `journalctl` work (they could not reach systemd before); the assistant's own
command runners and terminal shells no longer show up as containers or fill the activity feed.

**Claude Code, Codex and Vibe get the same knowledge**: the server map, the notes, the saved
how-tos and the owner's instructions, and a `pocketadm` command in the container for the records,
for notes and for running a command on the host (`pocketadm host '<command>'`, judged by the same
read-only rules).

**Notes instead of one memory text.** The assistant's memory was a growing Markdown file. It is
a list of short facts now, each with a topic, an optional subject, who wrote it and when it was
last confirmed: `remember` saves one fact (a near-identical one refreshes the existing note instead
of duplicating it, a correction names the note it replaces), `forget` drops one, notes with
credentials are refused. The prompt carries them grouped by topic, pinned and recent first,
within a budget. "Tidy up" merges duplicates and drops what is outdated, with one undo. The old
file is converted once. `GET/POST /api/agent/notes`, `PATCH/DELETE /api/agent/notes/{id}`,
`POST /api/agent/notes/{tidy|undo|clear}`; `/api/agent/memory` still reads and writes the text.

**Attachments in the chat.** `POST /api/chat/upload` stores a picture or file from the phone where
every assistant can open it (`/var/lib/pocketadm/uploads`, kept 30 days). Pictures go to models
that see images (Claude, OpenAI, Mistral and OpenRouter formats); a model that refuses them gets
the path instead, and the turn goes on. Context attached to a message shows as chips, not as text.

**Subscriptions.** Signing in to Claude runs `claude auth login` instead of driving the
terminal UI of `setup-token`: the server could not read Claude Code's answer once its loading
animation had filled the buffer, so every rejected code looked like "no reaction", and the next
paste hit a sign-in page that Claude Code had already replaced. Now a code is checked before it is
spent (both halves, from the current page), Claude's reason is shown, a fresh page comes with it,
and a token made with `claude setup-token` elsewhere can be pasted instead. Mistral Vibe runs any
model the Vibe sign-in reaches, and — billed per use — the ones only the Mistral API key reaches
(GLM, Mistral Large); the Mistral API provider lists GLM too, by names people know.

**Fixed:** "Remove key" stored its `-` as the key itself, so a provider looked connected forever
(the placeholder is cleaned up on start); Codex counted "Not logged in" as signed in. Every answer
records who wrote it; suggestions for the assistant come from the server's state
(`GET /api/ai/suggestions`).

**iPhone app 2.0** (new build): Server overview; themes (Midnight, Ocean, Aurora, Forest, Sunset,
Terminal, Nord, Paper, Arctic, Rosé); assistant behaviour with notes, how-tos, the server map and
instructions; attachments; model choice for Vibe; the model under each answer; a clearer Claude
sign-in.

## v0.25.0 — The watch as a conversation · push · files you manage · notes that say what changes

**The watch is a conversation now.** Its messages form one channel, newest at the bottom like
a chat in Element: short (one to three sentences, the background behind "Details"), with the
next step as a button. Write to it — "why is the disk so full?", "stop telling me about the
backups for a week", "be quiet tonight" — and it answers there, looking with its read-only
tools first, and mutes, pauses or remembers when asked. It still cannot change anything; it
says what the step is and hands it to the assistant. Turning the watch on retires the old
Sentinel digests and greets once. `GET /api/watch/channel`, `POST /api/watch/chat`.

**Push notifications.** The iPhone app registers its Apple push token with a small relay next
to the website (`push-relay/`, `pocketadm.com/push`) and hands the server a random relay id.
The server sends through the relay; the relay holds the Apple key, servers never see a device
token, the relay never learns which server a phone belongs to and keeps nothing of a message.
Previews can be turned off. What arrives: the watch's messages (from a chosen importance on),
and the assistant when it waits for your OK, finishes or stops on an error while nobody has the
chat open — the app says "away" before iOS suspends it. Where push cannot deliver, the app
falls back to background refresh. `GET/POST/PATCH/DELETE /api/push/devices`, `POST /api/push/test`.

**Update notes that say what changes.** Versions come from the image's own `*_VERSION`
variables when the OCI label is missing (Redis, nginx, PostgreSQL …); without any version, the
releases are chosen by build date; release candidates stay out unless the update is one; the
same version rebuilt is said to be a rebuild without asking a model. The summary covers only
those changes — up to four points, the risk, a recommendation — in the phone's language, and
is cached per image digest and language.

**Files you can manage.** Save text files (the previous version is kept for an undo; a file
that changed since it was opened is never overwritten without asking), upload, create files
and folders, rename, move, copy, unpack zip and tar archives, download a folder as a zip,
change permissions and delete — new files belong to whoever owns the folder. System folders,
the roots, home folders and PocketADM's own credentials cannot be deleted or moved; `/proc`,
`/sys` and `/dev` are never written. `GET /api/fs/start` says where to open: `/` when
PocketADM sees the whole server, otherwise its folders.

**Also:** chats report whether the agent is still working or waiting (`/api/chats`), file reads
carry their modification time and whether they may be changed, folders that are drives of their
own are marked, the activity titles cover file and watch actions, and a time-of-day dependent
test of the watch is stable now.

**iPhone app 2.0** (same version, new build): reconnecting chats — leaving the app no longer
ends in "Disconnected", the run and a pending approval come back — and the terminal re-attaches
the same way; Markdown with tables, headings, lists, checklists, quotes and code blocks; the
watch's channel with a reply field and notifications; activity in two halves (the server,
PocketADM); a file explorer that opens on `/`; a new icon.

## v0.24.0 — The watch · AI accounts · apps · live activity

**The watch replaces the digests.** The Sentinel loops sent a report every few hours whether
there was anything to say or not. The watch is one agent that decides for itself: it looks
around every few hours, investigates within minutes when the live activity shows trouble (a
container that died, a unit that failed, a disk filling up, the internet dropping — related
events bundled into one look), writes a short look back on Sunday evenings, and otherwise stays
silent. Its messages read like a note from a colleague, with the next step one tap away (the
container, the updates, the storage, the assistant). The guardrails live in code: quiet hours
(only critical messages at night), a daily limit per importance, muted topics, pauses, no
second message on a topic within twelve hours unless it got worse, a monthly budget, and
read-only tools. It runs on any connected AI — an API key, a local model or a subscription
through its CLI — and delivers to the app, ntfy and a Matrix room. "Helpful / not helpful"
on each message is read back on the next run.

**AI accounts.** Claude, ChatGPT and Mistral subscriptions connect from the phone: PocketADM
drives each CLI's own sign-in that works across devices — Claude Code's `setup-token` (the
long-lived token stays on the server), Codex's device login, and Mistral Vibe's delegated
browser sign-in over the Agent Client Protocol — installing the CLI first when it is missing.
Each feature picks its model: the assistant, the watch and the explainers (containers, updates,
health) can run on different accounts. **Mistral Vibe** joins Claude Code and Codex as a chat
engine (ACP: streaming, plans, approvals, resume).

**Apps instead of container lists.** `/api/services` groups containers into apps — shared name
prefixes, well-known families (Synapse + Element = Matrix; Prometheus + cAdvisor +
node-exporter = Monitoring), a lone database in a small project — and names every container so
it can be told apart ("Authentik · Worker", "PostgreSQL · Matrix"; compose-built images are named
after their service, not "Docker …"). Whole apps start, stop and restart in a working order. The
container detail adds masked environment variables, port bindings, networks with addresses,
health-check output, resources, processes, recent events, the restart policy, pause / resume /
kill, a cheap live stats poll and a live log tail.

**Dashboard, files, activity, health, updates**

- Network rates now come from the host's physical interfaces: the app container's own network
  namespace had made a busy server read "42 B/s". Disk I/O and internet loss join the history.
- `/api/storage` lists every drive with how full it is, USB disks recognised as external; the
  file browser shows dotfiles on request, owners and dates, folder sizes, search, and serves raw
  files for previews — PocketADM's own credentials (and Vibe's key) stay unreadable.
- `/api/activity` (+ a live SSE stream): Docker events, SSH logins and failed attempts, sudo,
  apt, kernel OOM kills and drives, systemd failures, internet outages and PocketADM's own
  actions, in one feed.
- The health report carries a 0–100 score, five areas, a plain explanation and one-tap actions
  per finding, and findings accepted on purpose. Backups set up as systemd timers count (they
  were reported as "no backup tooling"); permission requests expire after a week and merge by
  kind; pending updates are a warning, critical only when a security-relevant image is two
  months behind. A job removes unused images.
- Update details show the installed and the new version with build dates (from the registry's
  image config), the upstream releases in between — a pinned tag only follows its own line —
  what the service is, and what the restart does to the people using it. GitHub renames are
  followed (Nginx Proxy Manager's notes were missing), and well-known images map to their repos.
- Chats can be pinned, searched by content, deleted in bulk and exported as Markdown.

**iPhone app 2.0** (same version, new build): the watch and its settings, AI accounts with
in-app sign-in, an Apps / Containers tab with tiles and filters, a much richer container screen,
a health screen with a score and actions, the history graph's metric and range switch, drives
and folders, a live activity feed, update details with versions and impact, and an assistant
that folds runs of commands into one line, keeps its plan pinned on top, and manages chats
(search, pin, rename, share, edit and resend). Screens fall back to what an older server can
serve.

Tests: 840 on the server; the iOS decode check covers every new response (99 assertions).

## v0.23.0 — Scan, done · coding agents on your subscription · iPhone app 2.0

**Installing is finally the five-minute thing it was meant to be.** Since 0.19 the app port
binds to loopback, but the installer, the website and the app kept sending people to
`http://<server>:8090`, which a fresh install no longer answers. Now:

- **The installer ends with a QR code.** It holds the server's https address, a one-time
  pairing code and the fingerprint of the server's own TLS key. The iPhone app scans it and is
  signed in, trusting exactly that key. No domain needed: PocketADM serves HTTPS on 8443 with
  its own certificate (re-issued with the same key before it expires, so pairings last).
- **With a domain** (`--domain`), Caddy fetches a Let's Encrypt certificate. With your own
  reverse proxy (`--behind-proxy URL`), everything stays on loopback. Port checks, a ufw hint,
  settings kept in `.env` across re-runs; an existing install publishes nothing new.
- `python -m server.cli pair` shows a new QR any time; the SSH installer in the app shows the
  QR of the server it just installed.
- **One pairing format for every client** (`<server>/?pair=CODE&fp=KEY`). Until now the web app
  and the iOS app encoded different formats and could not scan each other's codes.

**Claude Code and Codex as engines — on your own subscription** (after Happy/Happier). Pick them
in the model menu once they are installed and signed in on the server. PocketADM speaks their
machine protocols (Claude Code's stream-json, Codex's app-server), streams their work to every
device, and turns each permission question into an approval tap. PocketADM's rules apply on
top; the session is resumed per chat; switching engines hands over a transcript.

**Security** — from a review of what the agent could do without a tap:

- Read-only now also means *stays on this server*: `curl`/`wget`/`dig`/`ping` to the internet
  and `fetch_url` ask first in Agent mode; local and container addresses still run on their own.
- Commands that were waved through but write or launch programs now ask: `sort -o`, `uniq IN
  OUT`, `date -s`, `hostname X`, `dmesg -C`, `sed e/w`, `git -c`, `rg --pre`, `VAR=x` prefixes
  such as `GIT_EXTERNAL_DIFF` and more. `ip` no longer trusts any word containing "show".
- **Sentinel loops are read-only in code**, not only in the prompt, and have no `fetch_url`.
- A chat only runs the tools its mode offers, whatever tool name a model writes.
- The agent's file tools refuse PocketADM's own credentials and the coding CLIs' logins.
- **WebSocket tickets** replace the token in WebSocket URLs (it ended up in proxy logs).
- A quote in a model's markdown link can no longer add attributes to the link, and the web UI
  runs under a strict Content-Security-Policy.

**iPhone app 2.0** — the native SwiftUI client replaces the web-view app in the App Store, with
the live demo on its first screen, QR pairing with certificate pinning, single sign-on and the
coding agents. It looks like iOS rather than like the web app: system colours in light and dark
mode, the system's bars and lists, More ordered like Settings, and the services' own logos
(the web client's Simple Icons, generated into the app with the same matching rules) instead of
emoji. In the read-only demo the terminal now opens the simulated shell instead of an error.
`codemagic.yaml` gained `ios-native-release`, which builds, photographs the app, uploads to
TestFlight and prepares the App Store version, and never submits it, and `ios-native-shots`,
which photographs every screen in both appearances. All Codemagic workflows pin Xcode 26.6.

Tests: 746.

## v0.22.0 — Sign in with Authentik

Self-hosters who already run an identity provider no longer need a separate
PocketADM password in the browser. *Settings → Security → Single sign-on* adds
a "Sign in with …" button to the sign-in screen, the way Nextcloud offers it.

- **Any OpenID Connect provider:** Authentik, Authelia, Keycloak, Pocket ID,
  Zitadel and others. Configuration is the issuer URL, client ID, client secret
  and an allow-list. The screen shows the redirect URI to register at the
  provider, with a copy button.
- **An extra way in, never the only one.** Password and 2FA keep working, and
  so do the native app and device pairing. A provider that is down or
  misconfigured cannot lock anyone out.
- **Strict about who gets in.** The allow-list (groups or usernames) is
  mandatory: this app is root on its host, and a provider application without
  an access policy would admit every account in the directory. Email is never
  matched, because many providers let users change their own address.
- **The flow:** authorization code with PKCE, a nonce, and state bound by
  cookie to the browser that started the sign-in. Each attempt and each
  one-time login code works once. The ID token is checked for issuer,
  audience, expiry and nonce. It arrives straight from the token endpoint
  over TLS, authenticated with the client secret, which per OIDC Core
  3.1.3.7 replaces the signature check. That is also why the issuer must be
  https. Groups that only the userinfo endpoint knows are picked up, but only
  for the same subject. The token never appears in a URL: the callback
  hands the app a one-time code that is valid for 60 seconds.
- **Audited:** setup, removal, every SSO sign-in (with the group or username
  that matched) and every refusal appear in the activity log.
- `tests/test_oidc.py` runs the whole flow against a fake provider. It pins
  every refusal: forged or replayed state, wrong browser, foreign issuer or
  audience, stale or future tokens, wrong nonce, users outside the
  allow-list, and email-only matches. 473 tests are green.

## v0.21.0 — The scan button responds, whatever breaks

App Review rejected 1.0.0 twice under Guideline 2.1(a), both times on an iPad
Air, with the same sentence: *"There was no response when we tapped on scan
again. No purpose string permission modal was prompted."*

- **Root cause: the scanner plugin's iOS argument contract.**
  `@capacitor/barcode-scanner` decodes the call into `OSBarcodeScanArgumentsModel`
  with plain `container.decode(...)` — not `decodeIfPresent` — for
  `scanInstructions`, `scanButton`, `cameraDirection` *and* `scanOrientation`.
  Its npm wrapper class fills those defaults in before they reach the bridge;
  this app has no bundler and calls the bridge proxy directly, so it has to send
  them itself. One missing key makes `JSONDecoder` throw, the call rejects with
  "Error decoding scan arguments" in microseconds, and neither the camera nor
  its permission prompt ever exist. The old UI then re-rendered an identical
  button — a tap that changed nothing on screen. Every decoded key is now sent,
  and `tests/test_pairing_scanner.py` pins the contract per key.
- **A second, independent route to the camera.** The native plugin is
  third-party code that no CI machine can exercise, so a plugin-level failure
  now falls through to `getUserMedia` plus a bundled `web/vendor/jsqr.js`
  decoder, in-page. Capacitor's `WebViewDelegationHandler` grants
  `requestMediaCapturePermissionFor`, so this route asks WebKit, WebKit asks the
  OS, and the OS shows the same `NSCameraUsageDescription` prompt. A broken
  plugin is now a slightly different camera UI instead of a rejected binary.
  (The browser/PWA path gains from it too: WKWebView and Firefox have no
  `BarcodeDetector`, so in-browser QR pairing worked in Chrome only.)
- **Every tap visibly responds, including the ones that fail.** The retry button
  is one stable node that is relabelled and disabled around each attempt, and a
  result never replaces the "Opening camera…" state faster than the eye can
  follow. Cancelled, denied, plugin-broken and no-camera-at-all each get their
  own honest sentence pointing at the manual pairing code — verified in a real
  browser at iPad viewport across all five outcomes.
- **The build now proves it wrote the purpose strings.** `ios-configure.sh` has
  to swallow PlistBuddy errors (`Add` fails when a key exists, `Set` when it
  does not), which meant a failed write was indistinguishable from a good one —
  and a missing `NSCameraUsageDescription` is a camera that never opens. String
  values now go through `plutil` (the value is its own argv element, so nothing
  re-parses it), and every key is read back afterwards; a mismatch fails the
  build with the plist dumped.
- **One tap into a running server, for people who don't have one yet.** The
  cold-start Connect screen offered three buttons that all presuppose a server:
  add one, scan its QR, or SSH into it from one you already have. Anyone
  evaluating PocketADM — and every App Store reviewer — arrives with none, so
  there is now a *Try the live demo* entry below an "or" rule. It signs in to
  the real read-only demo instance and opens the full app in about a third of a
  second, with nothing to type. A dead demo says so and leaves the button
  tappable rather than stranding you on a spinner, and the same offer appears
  inside *Add a server* so that dialog is never a one-way street.
  `tests/test_connect_screen.py` asserts the address the button dials is the
  address written in the App Review notes, so a renamed demo host can't quietly
  strand a future review.
- **The one-line installer is now one tap to copy.** Selecting a wrapped
  `curl … | bash` by hand on a phone is exactly the friction that stops someone
  standing up their first server. Every installer block gets a Copy button, with
  a select-the-text fallback for webviews that refuse the clipboard API.
- **Fixed: an invalid local token reload-looped the app forever.** `onAuthLost()`
  cleared the token for a *remote* server but not for the local one, so boot
  re-authed, got 401, and reloaded — never reaching the login screen. Observed
  live right after enabling 2FA.
- **Security: one-click catalog apps no longer publish on every interface.** All
  43 templates bound `0.0.0.0`, which Docker's DNAT puts beyond a host firewall's
  reach — a one-click Vaultwarden or Portainer was on the LAN, and on the public
  internet wherever the host has a routable address. Admin UIs now bind
  `127.0.0.1`; ports that exist to be spoken to by another machine (DNS,
  WireGuard, Syncthing, BitTorrent, Git-over-SSH) stay public. `discovery.py`
  reports `reachable_ports` so the UI shows a muted chip instead of a link that
  could only time out.

## v0.20.0 — A test suite, and the name is straight

Two pieces of pre-launch hygiene: the codebase gets its first automated tests,
and the last user-visible traces of the old "Helmsman" name become "PocketADM".

- **First test suite + a CI gate that must pass before any image ships.**
  The highest-risk logic in a tool that auto-runs root commands is
  `cmdpolicy.py` — the classifier that decides which shell commands run
  *without* an approval tap. A single false "read-only" would execute a
  mutating command silently. It now has ~180 table + property cases:
  destructive verbs hidden in `xargs`, `$()`, backticks, `bash -c`,
  `docker exec` inner commands and redirects are all pinned as mutating.
  Alongside it: the auth token flow (signing, expiry, generation-revocation),
  TOTP against the RFC 6238 vectors, the login rate-limiter, the demo-guard
  middleware, and integration credential-injection (secrets are asserted never
  to leak into the public listing, the agent prompt, or an outbound URL).
  `.github/workflows/build.yml` now runs `pytest` as a gate: the multi-arch
  image build `needs: test`, so a red suite can never publish an image.
- **Branding: the name a user actually sees is now PocketADM.** The TOTP issuer
  shown in authenticator apps (Google Authenticator / 1Password) and the
  first-run "admin password" log banner said "Helmsman"; both now say
  "PocketADM". Existing 2FA keeps working — the issuer label only affects new
  enrolments, not verification.
- **Install/catalog URLs moved off the rename redirect.** `DEFAULT_CATALOG_URL`
  and the SSH-bootstrap installer URL pointed at `github.com/maxaufknax/helmsman`,
  which only still resolves because of GitHub's permanent rename redirect —
  one new repo named `helmsman` and every fresh install would break. They now
  point directly at `maxaufknax/pocketadm`.
- **Documented the internal/external name split** in `docs/BRANDING.md`: what
  stays `helmsman` on purpose (Docker names, volumes, `HELMSMAN_*` env vars,
  FastAPI title — renaming them risks data loss for no user-visible gain) and
  what must read `PocketADM`.

## v0.19.0 — Don't get owned

PocketADM is a root-on-host gateway by design (Docker socket, the whole
filesystem, a real host shell). That trust model is honest and documented — but
it means the app has to be loud about the one deployment mistake that turns it
into a liability: hanging open on the public internet with only a password in
front of it. This release makes that mistake visible and hard to make by
accident, and hardens the last line of defense.

- **Public-exposure warning.** When the app is reached over an internet-facing
  host and no second factor is set, a persistent red banner now says so
  plainly — *anyone who guesses the password gets root* — and right after
  onboarding a gate forces a conscious choice: turn on 2FA (≈20 seconds with
  any authenticator) or explicitly accept the risk. Enabling 2FA clears it;
  the acknowledgement is remembered so it never nags twice. 2FA was always
  implemented — now the app actually pushes you to use it when it matters.
- **Login rate-limit is now persistent and stricter.** The brute-force
  limiter used to live only in memory, so every `docker restart` handed an
  attacker a fresh set of attempts. Failures are now stored on disk and
  survive restarts, and for a root gateway the threshold is tighter: 5 tries
  in 5 minutes trips a cool-off, 15 in an hour a longer ban. The public demo
  stays deliberately lenient.
- **Docs/CI:** clarified that the release pipeline ships to TestFlight only and
  never auto-submits to App Review.

## v0.18.1 — Mistral, and a hidden Haiku

- **Mistral as a fourth AI provider.** Add a key under *Settings → AI providers*
  and its models (mistral-large, magistral, codestral, ministral, …) show up
  in the Vibe model picker alongside Anthropic/OpenRouter/OpenAI — same
  tool-calling agent loop, since Mistral's API is OpenAI-compatible.
- **Fixed: Claude Haiku missing from the model picker.** The live Anthropic
  model list was truncated to the first 20 entries in API order (newest
  snapshot first), and with enough dated/legacy models on the account, Haiku
  fell past the cutoff and simply never appeared. Curated picks (Sonnet,
  Opus, Haiku) are now pinned to the front of the list regardless of raw API
  order, and the cutoff was raised to 40.

## v0.18.0 — The agent knows your server

Real chat transcripts showed where the time went: the agent spent 25 commands
(and half a million tokens) rediscovering facts the app already knew — which
compose stack a container belongs to, where its sources live — then asked for a
tap before every single `docker ps`. This release closes that gap.

- **Server map.** A live, auto-generated snapshot of the server — host facts,
  every compose stack with its host directory and services, standalone
  containers — is injected into the agent's system prompt. It stops exploring
  and starts acting. Fully visible (and switchable) under *Settings → Agent →
  Server knowledge*: what the agent knows is exactly what you can read there.
- **Skills.** Reusable how-to recipes (`/data/skills/*.md`), hermes-agent
  style: the agent reads the matching skill before a task and saves new ones
  after working out something non-obvious — so the next session starts smart.
  Three starter skills ship (compose deploys, web-service debugging, disk
  cleanup); view, edit, add or delete them in Settings. New tools:
  `read_skill`, `save_skill`.
- **Commands run on the host now.** `run_command` executes on the host as root
  (throwaway chroot helper — the same trusted door the terminal's host shells
  use), with real paths like `/srv/…`, a writable filesystem, and `docker
  compose` that resolves relative mounts correctly. File tools read and write
  host paths directly; new files inherit the folder's owner instead of
  becoming root's. `where:"app"` still targets the app container.
- **Read-only commands skip the approval tap.** A conservative classifier
  (`cmdpolicy.py`) recognises inspection commands — `docker ps/logs/inspect`,
  `ls`, `df`, `du`, `grep`, plus `docker exec` when the inner command is
  read-only — and runs them immediately in Agent and Plan mode, marked with an
  **auto** chip in chat and still written to the audit log. Anything mutating
  asks first, exactly as before. Toggle under *Settings → Agent → Autonomy*.
- **Prompt caching.** Anthropic (and Claude-via-OpenRouter) requests now set
  cache breakpoints, so each agent iteration re-reads the conversation at ~10%
  of the token price instead of full price. Cache reads/writes are folded into
  the usage numbers and priced correctly.
- **Desktop layout is fluid.** Views were capped at 1160px and the chat column
  at 860px — on a 1920px screen the app sat in a box unless you zoomed to
  140%. The Vibe chat now scales with the window (~77–85% of the pane, capped
  at 1400px) and the other views widen to 1440px.

## v0.17.0 — It stops feeling like a web page

Five things gave the app away as a website wearing an app's icon. They are the
kind of detail nobody names — you just come away thinking it's *a bit off*.

- **Fixed: haptics did nothing on iPhone.** Every tap was meant to answer with a
  small tick. None of them did. The plugin was in the binary the whole time; the
  app was looking for it in the wrong place. `Capacitor.Plugins` is filled in by
  each plugin's JavaScript package as it gets imported — and this app has no
  bundler and imports nothing, so that shelf was simply bare. It now asks the
  bridge for the plugin directly. iOS has no vibration API to fall back on, so
  there was nothing to notice failing: the phone just sat there. *Settings →
  Appearance* now states, on the device, whether the Taptic engine is connected —
  the one question no test on a desktop can answer.
- **Tabs switch instantly.** They used to cross-fade for 220ms. iOS tab bars cut
  straight to the next tab; the fade was the loudest tell in the app. Motion is
  now reserved for hierarchy, where it means something.
- **Settings is a page you push, not a tab you land on.** It slides in from the
  right off the gear, the bar turns into *‹ Home · Settings*, and it slides back
  out the way it came. **Swipe from the left edge** to go back — the gesture you
  try without being told, and whose absence reads as "this is a web page". A
  swipe that starts away from the edge still belongs to the content.
- **The tab bar stays where you left it.** It used to hide as you scrolled down
  and come back as you scrolled up. That is *browser* behaviour — Safari does it,
  iOS apps do not, and a tab bar that runs from your thumb is not a feature. It
  also animated a layout property on every direction flip, relaying out the whole
  shell mid-scroll. The keyboard is now the only thing that takes it away, since
  there it earns the room for the composer.
- **A tap outside a text field puts the keyboard away.** There was no way out of
  one: the grey *‹ › Done* accessory bar is deliberately off (it looks like a web
  form, which is the thing we're avoiding) and an iOS field has no Return that
  dismisses. Every field in Settings was a trap. Controls stay exempt — tapping
  one either moves focus itself or, like *send*, means to keep the keyboard up.
- **Home: the summary rows have a name and some air.** *56 of 58 running* and its
  two neighbours sat flush against the metric tiles, unlabelled — neither the
  grid nor the rows carried a margin between them. They are now **At a glance**,
  set off the tiles the way **Latest findings** is set off them.

## v0.16.0 — Home is a home again, and the header clears the notch

- **Fixed: the header hid under the Dynamic Island.** v0.15 gave the top bar to
  the Server tab alone, but the top bar was the only thing reserving the strip
  iOS keeps for the notch — so on Vibe, Term, Health and Apps the first row
  climbed underneath the hardware, and Vibe's *Chats* / *New* buttons were
  unreachable. Only the native app could show this: in a browser that inset is
  zero. The shell now keeps a backdrop where the top bar was, so every view
  starts below the status bar and collapses it to nothing on a device with no
  inset.
- **Home is back, and Settings moved behind a gear.** Merging Home into Settings
  meant the app opened on a settings form. The first tab is **Home** again: the
  vitals you had before, then a doorway into whatever needs you. Settings are
  one tap away on the gear, top right — a page you visit and leave, not a tab.
- **Latest findings on Home.** What the background agents actually found now
  greets you instead of hiding behind a bell you had to think to press.
  Nothing to report, nothing shown.
- **Denser, in the places that were costing you a screen.** The vitals are three
  across instead of two (five numbers, two rows, no scrolling). Apps lost a
  redundant heading and a lede and now carries its counts in the filters
  themselves. Update cards fit their actions on one row — *ignore* moved into
  the ⋯ sheet with the other ways to apply it. Health and Apps got a compact
  sticky page header instead of the top bar.
- **Fixed: the demo's Terminal tab showed an error.** It asked the server for a
  session first, which the read-only guard refused, so a visitor met *"couldn't
  open a session"* over an empty black rectangle — and that was the App Store
  screenshot. The demo never needed one: its shell is simulated.

## v0.15.0 — One server, five tabs, and reports you can actually read

- **Home and More are gone; Server took their place.** Once the vitals moved to
  Health and the services moved to Apps, Home had nothing of its own left and
  two "meta" tabs sat side by side. There are now five tabs — **Server · Vibe ·
  Term · Health · Apps** — and Server opens with a glance (vitals, what's
  running, updates, checks) where every row is a doorway to the tab that owns
  the detail, followed by every setting.
- **Services and the App Store are one tab.** "What is on my server" and "what
  can I put on my server" were two halves of one question living on different
  tabs. Apps now has *On this server* (everything running, grouped by what it
  does, in plain language) and *Add new* (the store).
- **The vitals live on Health.** CPU / RAM / disk / internet sit above the
  updates and checks that explain them. Tiles still open their history graphs.
- **The top bar only appears on Server.** Terminal, Vibe, Apps and Health get
  those pixels back. The notification count moves onto the Server tab so
  nothing raised while you're elsewhere goes unseen.
- **The tab bar hides as you scroll down** a long list and comes back the
  moment you scroll up.
- **Pull-to-refresh actually tracks your finger.** It had a permanent CSS
  transition on it, so every touch move animated *toward* your finger with an
  overshoot curve instead of following it — the wobble. Its opacity was also
  computed as a length, which is invalid, so the browser dropped it. It is now
  a ring that fills as you pull, on Health, Apps and Server.
- **Background agent reports are readable.** The Sentinel loops recorded only
  a verdict; the run itself was thrown away, so "your SSH is exposed" was a
  claim you had to take on faith, and the only thing you could do with it was
  chat to a *different* agent about it. Loops now record every step they take,
  and **Read report** shows the finding, the write-up, and each command with its
  output — plus *Run again*.
- **A terminal with no session shows a launcher**, not a dead black rectangle:
  the shells still running server-side (walk back into one, or end it), the
  places worth one tap, and a way to the file browser.
- **Three ways to apply an update**, matching how the rest of the app works: let
  it do it (snapshot, pull, recreate, health-check), do it yourself in the
  terminal, or hand it to the agent. The terminal option offers the real
  `docker compose pull && up -d` for compose-managed stacks — in a *host* shell,
  because running compose from our container would resolve the stack's relative
  bind mounts under `/host`.
- **OpenRouter's free model router.** `openrouter/free` costs nothing and still
  supports tool calls, so the agent works on it. Free models were previously
  filtered out entirely; they now get their own group in the model picker, and
  only tool-capable ones are offered — a free model that can't call tools is a
  dead end here.
- Fixed: the public demo served a months-old image because
  `docker-compose.demo.yml` paired `build: .` with a registry `image:` tag that
  stopped being published when the repo was renamed — so `up -d` silently reused
  a stale pull. The demo image is now a local build artifact.
- Rebrand leftovers: the README pointed at `ghcr.io/maxaufknax/helmsman`, which
  froze at the last pre-rename build (GHCR, unlike git, does not redirect), so
  "prefer a prebuilt image?" handed people v0.8.

## v0.14.0 — Terminal sessions that survive, and graphs that explain themselves

- **Persistent terminal sessions.** The shell now lives on the *server*
  (like the Vibe chats) — websockets only attach to it. Lock your phone,
  switch to the laptop, come back: the session is still there, scrollback
  replays, and several devices can watch the same session live. Claude Code
  or a long build keeps running while the app is closed. The picker
  (toolbar title) lists open sessions first — attach, or end them — then
  everywhere a new shell can open. Sessions end on server restart; the UI
  says so.
- **Launch coding agents where you mean.** *Launch* on Claude Code / Codex /
  Mistral Vibe now asks **who runs it** (PocketADM's box or a real host
  login like `maxaufknax@stream`) and **which folder it starts in**
  (defaults to your workspace) — no more landing as the app user inside
  PocketADM's own home.
- **Metric graphs grew up.** New 6 h / 24 h / 7 d ranges backed by a
  5-minute long-history that survives restarts (7 days, persisted to the
  data volume). KPIs now show low/high next to current/average; the legend
  is color-keyed; the crosshair tooltip carries the date on long ranges.
- **Scrub haptics.** Dragging a finger across a graph ticks softly as the
  crosshair snaps from sample to sample — and taps firmer when it lands on
  an anomaly marker.
- **Anomaly markers explain themselves.** The red/blue dots are now
  tappable: PocketADM pulls the Docker engine events and its own action log
  from around that moment ("nextcloud restarted", "update applied …") and
  shows them under the graph — plus *Ask AI what caused this*, prefilled
  with the anomaly and those events.
- **Remove anything.** Containers and whole service units can be removed
  from their detail sheets — including self-managed ones, not just App
  Store installs (with a clear explanation that named volumes stay).
  PocketADM refuses to remove itself.
- **Services on Home, tidied.** Colored running/issues summary in the
  header, a proper search field, sticky group headers, status as a badge on
  the service icon, one clean port chip and a chevron — cards read calmer
  and tap better.
- **Pull-to-refresh** on Home, with the arming tick and spinner you expect
  from a native app; over-scroll chaining and browser bounce are gone
  app-wide.
- **Keyboard & composer.** While typing, the mode/model strip and plan
  panel fold away so the conversation gets every pixel; tapping Send no
  longer steals focus (the keyboard stays up between messages).
- **Native QR scanning.** The pairing scanner uses the official Capacitor
  barcode plugin in the iOS/Android shell (`BarcodeDetector` doesn't exist
  in WKWebView); the browser/PWA keeps the web path.
- **Desktop rail fix.** The active tab no longer shows a stray transparent
  square around its icon — the rail row highlight is the indicator.
- Fixes: `docker events` queries are clamped to the past (a future bound
  made the engine hold the request open); PTY children are reaped (no more
  zombie processes from closed shells); connection dot moved into the
  server switcher.

## v0.13.0 — It feels like a phone app now

The whole release is about one thing: PocketADM on a phone should feel as
good as ChatGPT or Claude — especially the keyboard, the composer and the
way the app responds to your fingers.

- **Native bridge (`native.js`).** A small platform layer that wires up the
  Capacitor shell — keyboard events, status bar, Taptic engine — with clean
  fallbacks for the browser/PWA (visualViewport keyboard tracking,
  `navigator.vibrate`). The web app itself never talks to Capacitor.
- **The keyboard finally behaves.** Opening the keyboard slides the tab bar
  away so the composer sits directly on top of the keyboard (in the native
  app the webview resizes with it — no more covered input). The transcript
  keeps the newest message in view, and dragging the chat dismisses the
  keyboard, exactly like the big chat apps. Text fields are 16px on touch
  devices so iOS never zoom-jumps into a focused field; the native shell
  additionally pins the viewport zoom.
- **A real composer.** Attach, input and send now live in one soft pill that
  grows with your message (up to ~5 lines). The send circle is dimmed while
  empty, springs in when there's something to send — and morphs into a red
  stop button while the agent is working (typing a steer flips it back).
- **Haptics, everywhere it matters.** A barely-there tick on every control,
  a slightly firmer tap on tab switches and toggles, and real feedback at the
  moments that count: message sent, approval requested, Allow tapped, agent
  finished (success), checkpoint reached (warning), error (buzz). Tunable
  under *More → Appearance*; fully respects the new toggle and never fires
  on desktops.
- **Status bar & keyboard match the theme.** Light text over dark themes,
  dark over Daybreak — updated live when you switch, including the iOS
  keyboard appearance and the Android status-bar color.
- **Touch ergonomics.** Allow/Deny are now full-width, thumb-sized buttons;
  message actions, mode buttons and top-bar icons got honest hit areas; tap
  highlights, long-press callouts and accidental text selection on chrome are
  gone. A floating "jump to latest" bubble appears when you scroll up.
- **Android ready.** Hardware back closes modals / returns Home before
  minimizing, and the app reconnects its live streams when foregrounded.

## v0.12.1 — Visual polish, everywhere

- **App-wide design refresh** (pure CSS layer, all five themes): ambient
  theme-aware depth glow behind every screen, springy tab-bar with a glowing
  active pill, gentle cross-fades between views, gradient metric bars with a
  soft glow, satisfying press feedback on every button, message/tool-card
  entrance animations in the chat, a glassy login card, blurred modal backdrop
  with a spring slide-up, and input focus rings. Fully respects
  `prefers-reduced-motion`.
- **pocketadm.com relaunch of the hero**: the phone mockup is now a faithful,
  *interactive* recreation of the real app — five screens (Home, Vibe Code,
  Terminal, Health, Apps) with their own animations: metrics count up and bars
  fill, the agent run plays out step by step (plan → tools → a pulsing Allow
  that gets tapped → result), the terminal *types live* as
  `maxaufknax@stream:~$` and launches `claude`, the Redis update runs and
  finishes, app rows rise in. 3D cursor tilt with a moving glare, swipe to
  switch screens on touch, auto-rotation that stops when you interact.
  Fixed the landing container serving a stale named volume instead of the
  bind-mounted `public/` directory.

## v0.12.0 — A terminal you can actually use on a phone

- **Real host-user shells.** The terminal can now open a genuine login shell as
  any of your host's Linux users — e.g. `maxaufknax@stream` — not just the app's
  own container. This is what lets you run the exact commands the agent suggests
  (files in your home, `sudo`, the host's `docker`). It uses the same audited
  chroot-into-host door the account manager already uses; no new trust boundary.
- **A clear, grouped "Open a shell" picker** (`/api/terminal/targets`) replaces
  the long flat dropdown: *This server* (the PocketADM app box + host logins)
  and *Service containers*, each with an icon, name and one-line description.
- **`claude` / `codex` now actually launch.** The base image's `/etc/profile`
  reset `PATH` for login shells and dropped `~/.local/bin`, so installed agents
  were "command not found". The persistent HOME now ships a `.bash_profile`
  that restores the path (and a calm `pocketadm:` prompt via `.bashrc`).
- **Mistral Vibe CLI** joins Claude Code and Codex in *Terminal → Agents*
  (`vibe`, Devstral-powered; sign in with a Mistral account or API key).
- **Mobile copy/paste.** A dedicated **Paste** button (with a long-press
  fallback sheet when the browser blocks clipboard reads), plus **Copy
  selection** in the overflow menu.
- **Redesigned, phone-first terminal toolbar.** The Agent/Reconnect buttons no
  longer run off-screen: a flexible target picker + compact icon buttons +
  an overflow menu. **Simple / Advanced display modes** (Advanced adds control
  keys: ^D ^Z ^R ^L ^A ^E, Home/End, PgUp/PgDn, `|`, `~`) and a text-size
  control. The terminal also **auto-reconnects** when you reopen the app.
- **See what the agent changes to files.** `write_file` / `edit_file` tool
  cards now show a **+added / −removed** stat and an expandable, colored diff
  — like a code review — for live turns and on reload.
- **"What is this?" streams live.** The explainer now shows the answer forming
  token-by-token (so you can tell it's working) and offers **Continue in chat**,
  which carries the explanation into a Vibe chat as context.

## v0.11.0 — Polish for release: edit messages, richer updates, backups, coding CLIs

- **Edit & retract sent messages** (Claude-Code-style rewind): tap any of your
  messages → *Edit* (rewinds the chat to that point and resends your new
  version) or *Rewind* (takes the message back into the composer). Works across
  devices — the server truncates the shared history.
- **Name your chats**: tap the title in the chat header, or the ✎ in the chat
  list. Renames sync live to every connected device.
- **Extended thinking got effort tiers**: off → low → medium → high, cycling on
  the 💭 button — mapped to each provider's real knob (Anthropic thinking
  budgets, OpenRouter/OpenAI reasoning effort). The button only appears for
  models that support it, and the default is now **off**.
- **Quick-instruct (⌁) grew up**: pick Agent/Auto/Plan, and an optional
  *Model & thinking* fold with the full model list — without leaving the sheet.
- **Updates tell you much more**: installed version (from the image's OCI
  label) and build date on every row, plus a **Details** sheet per app with the
  latest upstream releases and their notes (GitHub), links, and one-tap update.
- **Checks got smarter and broader**: unused-image/orphaned-volume detection,
  PocketADM's own security posture (2FA, failed logins), backup-tooling
  detection — and a new **Agent tasks** group that surfaces open permission
  requests and background-agent findings so nothing the agent hit mid-session
  gets forgotten.
- **App Store more than doubled**: 43 curated apps (Immich, Pi-hole, wg-easy,
  ntfy, Duplicati, Mealie, Actual Budget, BookStack, Umami, Netdata, SearXNG,
  Open WebUI, …), each with plain-language what/why. Every install dialog now
  offers **“Set up with AI instead”** — the agent asks about ports, storage,
  reverse proxy and backups, then installs and verifies.
- **Backups**: More → Backup exports everything PocketADM knows (settings,
  keys, chats, memory, app definitions, audit log) as one archive — and
  restores it. The Checks tab nags about missing *data* backups separately.
- **Claude Code & Codex in the terminal**: Terminal → *Agents* installs
  Anthropic's/OpenAI's coding CLIs onto the data volume (they and their logins
  survive updates). Sign in with your existing Claude Pro/Max or ChatGPT
  subscription — no API key needed. The local shell now uses a persistent HOME.
- **Fixes**: “What is this?” buttons no longer fail with *bad action* (route
  shadowing); the dead gap between composer/terminal key bar and the tab bar is
  gone (double safe-area inset); QR handoff button uses a real QR icon.

## v0.10.0 — Services, not containers: a unified Home

- **Home groups by what things *do*, not by Docker plumbing.** A homeserver runs
  dozens of containers, but most belong together — `nextcloud` + `nextcloud-db` +
  `nextcloud-redis` + `nextcloud-cron` are *one* service. Home now folds containers
  into **service units** (one user-facing app plus its database/cache/worker
  dependencies) and files each under a **functional category** (Files & Sync,
  Media, Monitoring, Passwords…). A 56-container box that used to render as one
  giant "docker" list of 50+ rows now reads as ~30 tidy, categorised services.
  Distinct apps that merely share a compose project (grafana + prometheus in a
  `monitoring` stack) stay separate; multi-container apps with default
  `project-service-N` names still fold correctly.
- **Three groupings, one tap apart.** *Function* (default, by category), *Stack*
  (by Docker compose project) and *Raw* (every container, unfolded) — full
  technical transparency is always one switch away.
- **Service detail = the whole app.** Opening a service shows a rolled-up state,
  aggregate **Start/Stop/Restart all**, every published port, its App Store
  linkage (open · uninstall · website · mobile clients), AI helpers for the whole
  service, and the list of member containers — tap any to drop into the full
  per-container view.
- **Home ↔ App Store, de-duplicated.** Installed apps in the store get a **Manage**
  button that jumps straight to their unified service view in Home; the service
  view links back to the store. Locally-built images get clean names
  (`docker-ops-api` → *Ops Api*) instead of raw image strings.

## v0.9.0 — Store track, explorer, context & a lighter More tab

- **Cold-start Connect screen.** When the app isn't served by a server (the native
  client shell, or any device with no server behind it), PocketADM now opens a
  first-run Connect screen: add a server by address + password, scan a pairing QR,
  or set up a brand-new server. The server-hosted PWA still shows the normal login.
- **SSH bootstrap.** Install PocketADM onto another Linux machine over SSH, straight
  from a server you're already signed into. The installer runs remotely and streams
  its log; the resulting URL + admin password are captured so the fresh server is one
  tap away in your list. Credentials are used once and never stored (`bootstrap.py`,
  `POST /api/bootstrap/ssh`).
- **Capacitor client scaffold.** `client/` packages the PWA as a native iOS/Android
  app for the App Store / Play Store — the UI is unchanged, the shell just bundles it
  and boots into the Connect screen. See `client/README.md`.
- **File Explorer.** Browse your server's files (within the allowed workspace roots)
  from the Terminal tab: navigate folders, preview text files, jump into the terminal
  at any path, or attach a file/folder to a chat. Backed by an extended `/api/fs`
  (now returns file entries) and a new `/api/fs/read`.
- **Attach context to chats.** Instead of stuffing prompts, attach real things — a
  service/container, an app, a file or folder, or the server overview — as first-class
  context shown to the agent (chips above the composer, `＋` button). App and container
  cards get a direct "Attach to chat".
- **Compacted More tab.** The long settings scroll is now grouped behind a compact
  chip nav (Server · Security · AI · Agent · Automation · Look) that shows one section
  at a time.
- **Apps & Services filters.** The App Store gets search + category chips (incl.
  Installed); the Services list gets All/Running/Issues + a live search.

## v0.8.0 — Watch it, keep working, run it locally

- **Device-independent live sessions.** The agent now runs as a server-side task
  per chat, decoupled from the WebSocket: closing the app or locking the phone no
  longer kills the work. The same chat streams live to every connected device,
  reconnects replay finished turns plus the in-flight turn, and the chat WS
  auto-reconnects on focus.
- **Steering + queue.** Send a message *while the agent is working* — it's injected
  mid-turn or queued for the next one. Dedicated stop button; the send button always
  sends.
- **Local AI (Ollama).** Auto-detect a running Ollama, connect to an existing
  container non-destructively (joins its Docker network, survives redeploys) or
  install one in a tap. RAM-aware model recommendations, downloads with live
  progress, and local models wired straight into the chat picker. No cloud key needed.
- **Service detection.** New containers the agent brings up are surfaced in the chat
  with Open / Logs / ✦ Finish setup actions.
- **Open commands in the terminal.** Every `run_command` tool card can drop its
  command onto the terminal prompt to run and watch yourself.
- **Instruct anywhere + slash commands.** An ⌁ button sends an instruction to the
  agent from any screen; `/agent /auto /plan /chat /terminal /remote /new /help`.
- **Remote handoff.** `/remote` (or the 🔗 button) shows a QR/deep-link that opens
  the exact live chat on another device and keeps streaming.

## v0.7.0 — Snapshots, multi-server, demo & CI

- Snapshot-before-update with one-tap rollback (restore points).
- Multi-server support with QR device pairing; per-server tokens.
- Sentinel de-duplication (folded findings, `×N`, no repeat push spam).
- Online app catalog (remote-served, override with your own JSON).
- Read-only demo mode (`HELMSMAN_DEMO=1`) with believable sample data.
- CI: multi-arch image (amd64 + arm64) published to GHCR.

## v0.6.0 — Settings & server management

- Real server identity + Linux user management (create, lock, admin, password).
- AI usage charts (per-model breakdown, 7/30/90-day ranges).
- Custom instructions separate from auto-memory; per-tool on/off switches.
- Default workspace picker; friendlier Sentinel and integration cards.

## v0.5.0 — Security hardening

- TOTP 2FA (stdlib), token revocation via generation counter, "sign out others".
- Append-only audit log of every action, including the AI's tool calls.

## v0.4.0 — Persistent chats, Sentinel, integrations

- Server-persisted multi-chat conversations with archive/delete.
- Sentinel background loops (security / updates / health / custom) + ntfy push.
- DNS/API integrations with server-side credential injection (`integration_request`).

## v0.3.0 — Agent tools, memory & proactive UI

- More agent tools (`edit_file`, `search_files`, `fetch_url`, `update_memory`) and a
  persistent memory file injected into every prompt.
- Thinking streaming, stop button, workspace browser.
- "Ask AI / Fix with AI" buttons across updates, checks, containers, logs, metrics.

## v0.2.0 — Modes, updates, health

- Chat / Plan / Agent / Auto modes, per-provider model picker, token/cost tracking.
- Background update jobs with live logs and rollback; script-based health checks.

## v0.1.0 — MVP

- Dashboard, container management, Vibe Code agent, web terminal, app store.
