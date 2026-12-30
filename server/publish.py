"""Give an app an address of its own: a domain, with a certificate.

The way in is the reverse proxy the server already has. PocketADM can work with
Nginx Proxy Manager (through its own interface, signed in once) and with Caddy
when it was set up by PocketADM; a server without any proxy gets that Caddy on
request. For everything else it says what to enter.

The proxy reaches an app by its name on a Docker network both are in. If there
is none, the app joins the proxy's. That link is not in the app's compose file,
so it is gone when the app is created anew; `heal` puts it back.
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import tarfile
import io
import time
from typing import Callable

import httpx

from . import config, dockerapi, home, hostnet, jobs, recreate, store, tasks

Log = Callable[[str], None]
FILE = config.DATA_DIR / "published.json"
CADDY = "pocketadm-proxy"           # the one set up here; install.sh's is pocketadm-caddy
CADDY_IMAGE = "caddy:2-alpine"
SITES = "/data/pocketadm"           # in the Caddy container, on its volume
IMPORT = f"import {SITES}/*.caddy"
NETWORK = "pocketadm-proxy"
DOMAIN = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
BUILT_IN = {"bridge", "host", "none"}
_lock = asyncio.Lock()


def records() -> list[dict]:
    return store.read_json(FILE, [])


def _save(rows: list[dict]) -> None:
    store.write_json(FILE, rows)
    home.forget_domains()


def clean_domain(text: str) -> str:
    """"https://Cloud.Example.com/x" -> "cloud.example.com"."""
    name = re.sub(r"^[a-z]+://", "", (text or "").strip().lower()).split("/")[0].split(":")[0].strip(".")
    try:
        name = name.encode("idna").decode()
    except UnicodeError:
        pass
    if not DOMAIN.fullmatch(name):
        raise ValueError("This is not a domain, like cloud.example.com")
    return name


# ------------------------------------------------------------- the proxy

async def proxy() -> dict:
    """The server's reverse proxy, and what is missing before it can be used.
    needs: "" ready | "login" | "setup" (there is none) | "manual"."""
    containers = await dockerapi.list_containers(all_=False)
    for c in containers:
        if "nginx-proxy-manager" in c["image"]:
            ok = bool((config.settings.get("npm") or {}).get("token"))
            return {"kind": "npm", "name": "Nginx Proxy Manager", "container": c["name"], "needs": "" if ok else "login"}
    for c in containers:
        if c["image"].split("/")[-1].startswith("caddy"):
            code, text = await _exec(c["name"], "cat", "/etc/caddy/Caddyfile")
            ready = c["name"] == CADDY or (code == 0 and IMPORT in text)
            return {"kind": "caddy", "name": "Caddy", "container": c["name"], "needs": "" if ready else "manual"}
    for c in containers:
        if "traefik" in c["image"]:
            return {"kind": "traefik", "name": "Traefik", "container": c["name"], "needs": "manual"}
    taken = {80, 443} & (hostnet.listening() | {p["public"] for c in containers for p in c["ports"]})
    if taken:
        return {"kind": "other", "name": "another web server", "container": "", "needs": "manual"}
    return {"kind": "none", "name": "", "container": "", "needs": "setup"}


async def _exec(container: str, *cmd: str, stdin: bytes | None = None, timeout: int = 60) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker", "exec", *(["-i"] if stdin is not None else []), container, *cmd,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"{container} did not answer in time")
    return proc.returncode or 0, out.decode("utf-8", "replace")


# --------------------------------------------------- Nginx Proxy Manager

class SignIn(ValueError):
    """Nginx Proxy Manager wants to know who is asking."""


async def _npm(container: str, method: str, path: str, body=None, token: str | None = None, timeout: int = 30):
    """Ask its interface from inside its own container: its port does not have
    to be reachable for that, and nothing secret shows in a process list."""
    def quoted(text: str) -> str:
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    token = (config.settings.get("npm") or {}).get("token", "") if token is None else token
    lines = [f"url = {quoted('http://127.0.0.1:81/api' + path)}", f"request = {method}", 'write-out = "\\n%{http_code}"',
             'header = "Content-Type: application/json"']
    if token:
        lines.append(f"header = {quoted('Authorization: Bearer ' + token)}")
    if body is not None:
        lines.append(f"data = {quoted(json.dumps(body))}")
    code, out = await _exec(container, "curl", "-s", "-K", "-", stdin="\n".join(lines).encode(), timeout=timeout)
    text, _, status = out.rpartition("\n")
    if code or not status.isdigit():
        raise RuntimeError("Nginx Proxy Manager does not answer")
    try:
        data = json.loads(text) if text.strip() else None
    except ValueError:
        data = None
    if int(status) >= 400:
        error = (data or {}).get("error") or {}
        why = str(error.get("message") or f"it answered {status}")
        if int(status) in (401, 403) or "token" in why.lower():
            if token and token == (config.settings.get("npm") or {}).get("token"):
                npm_logout()        # it expired, or was withdrawn: the next look asks for the sign-in
            raise SignIn("Nginx Proxy Manager asks for a new sign-in")
        raise RuntimeError(f"Nginx Proxy Manager: {why[:400]}")
    return data


async def npm_login(email: str, password: str, code: str = "") -> None:
    """Trade the sign-in for a pass that lasts a year; the password is not kept."""
    p = await proxy()
    if p["kind"] != "npm":
        raise ValueError("Nginx Proxy Manager does not run on this server")
    try:
        t = await _npm(p["container"], "POST", "/tokens", {"identity": email.strip(), "secret": password}, token="")
        if t.get("requires_2fa") or t.get("challenge_token"):
            if not code:
                raise ValueError("code")
            t = await _npm(p["container"], "POST", "/tokens/2fa", {"challenge_token": t["challenge_token"], "code": code}, token="")
        long = await _npm(p["container"], "GET", "/tokens?expiry=1y", token=t["token"])
    except SignIn:
        raise ValueError("Nginx Proxy Manager does not know this e-mail and password")
    except RuntimeError as e:
        raise ValueError(str(e))
    config.settings["npm"] = {"token": long["token"], "email": email.strip(), "since": time.time()}
    config.save_settings(config.settings)


def npm_logout() -> None:
    config.settings.pop("npm", None)
    config.save_settings(config.settings)


def _covers(names: list[str], domain: str) -> bool:
    return domain in names or "*." + domain.partition(".")[2] in names


def _certbot_says(text: str) -> str:
    """The reason, out of what certbot prints around it."""
    m = re.search(r"Detail: ([^\n]+?)(?: Hint:|$)|(DNS problem[^\n,]+)|(too many [^\n]+)", text, re.M)
    return f" It says: {next(g for g in m.groups() if g)[:250]}" if m else ""


async def _npm_publish(p: dict, domain: str, host: str, port: int, log: Log) -> dict:
    hosts = await _npm(p["container"], "GET", "/nginx/proxy-hosts")
    if any(domain in h.get("domain_names", []) for h in hosts):
        raise ValueError(f"{domain} already leads somewhere in Nginx Proxy Manager")
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    certs = [c for c in await _npm(p["container"], "GET", "/nginx/certificates")
             if _covers(c.get("domain_names") or [], domain) and str(c.get("expires_on", "")).replace(" ", "T") > now]
    if certs:
        cert = max(certs, key=lambda c: str(c["expires_on"]))
        log(f"Using the certificate for {', '.join(cert['domain_names'][:3])}")
    else:
        log("Getting a certificate from Let's Encrypt (up to two minutes) …")
        ask = {"provider": "letsencrypt", "domain_names": [domain], "meta": {"dns_challenge": False}}
        try:
            cert = await _npm(p["container"], "POST", "/nginx/certificates", ask, timeout=240)
        except RuntimeError as e:
            if "letsencrypt" not in str(e) and "propert" not in str(e):
                raise RuntimeError("Let's Encrypt did not give out a certificate. Ports 80 and 443 have to lead from the "
                                   f"internet to this server, and {domain} to its address." + _certbot_says(str(e))) from e
            ask["meta"] |= {"letsencrypt_agree": True, "letsencrypt_email": config.settings["npm"]["email"]}   # before 2.13
            cert = await _npm(p["container"], "POST", "/nginx/certificates", ask, timeout=240)
    log("Adding the address …")
    row = await _npm(p["container"], "POST", "/nginx/proxy-hosts", {
        "domain_names": [domain], "forward_scheme": "http", "forward_host": host, "forward_port": port,
        "certificate_id": cert["id"], "ssl_forced": True, "http2_support": True, "allow_websocket_upgrade": True,
        "block_exploits": True, "caching_enabled": False, "hsts_enabled": False, "hsts_subdomains": False,
        "access_list_id": 0, "advanced_config": "", "locations": [], "meta": {}}, timeout=60)
    return {"npm_id": row["id"]}


async def _npm_remove(p: dict, record: dict) -> None:
    rows = await _npm(p["container"], "GET", "/nginx/proxy-hosts")
    row = next((h for h in rows if h["id"] == record.get("npm_id") and h.get("domain_names") == [record["domain"]]), None)
    if row:                     # changed or deleted by hand meanwhile: then it is not ours any more
        await _npm(p["container"], "DELETE", f"/nginx/proxy-hosts/{row['id']}")


# ------------------------------------------------------------------ Caddy

async def _put(container: str, folder: str, files_: dict[str, str]) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, text in files_.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(text.encode()), 0o644
            tar.addfile(info, io.BytesIO(text.encode()))
    await recreate._call("PUT", f"/containers/{container}/archive", "The proxy's settings could not be written",
                         params={"path": folder}, content=buf.getvalue())


def _caddyfile(container: str) -> str:
    return f"{SITES}/Caddyfile" if container == CADDY else "/etc/caddy/Caddyfile"


async def _caddy_reload(container: str) -> None:
    code, out = await _exec(container, "caddy", "reload", "--config", _caddyfile(container), "--adapter", "caddyfile")
    if code:
        errors = [line for line in out.splitlines() if "Error:" in line or '"error"' in line] or out.splitlines()[-2:]
        raise RuntimeError("Caddy does not accept this: " + " ".join(errors)[:400])


async def _caddy_publish(p: dict, domain: str, host: str, port: int, log: Log) -> dict:
    await _exec(p["container"], "mkdir", "-p", SITES)
    await _put(p["container"], SITES, {f"{domain}.caddy": f"{domain} {{\n\tencode zstd gzip\n\treverse_proxy {host}:{port}\n}}\n"})
    try:
        await _caddy_reload(p["container"])
    except RuntimeError:
        await _exec(p["container"], "rm", "-f", f"{SITES}/{domain}.caddy")
        raise
    log("Caddy gets the certificate from Let's Encrypt now …")
    return {}


async def _caddy_remove(p: dict, record: dict) -> None:
    await _exec(p["container"], "rm", "-f", f"{SITES}/{record['domain']}.caddy")
    await _caddy_reload(p["container"])


async def set_up(log: Log) -> None:
    """A Caddy of our own, on a server that has no reverse proxy yet."""
    if (await proxy())["needs"] != "setup":
        raise ValueError("Ports 80 and 443 are in use, so there already is a web server")
    log("Downloading Caddy …")
    await dockerapi.pull_image_stream(CADDY_IMAGE, lambda *a: None)
    r = await recreate._call("POST", "/networks/create", "The network could not be created", ok=(409,),
                             json={"Name": NETWORK, "Driver": "bridge", "Labels": {"pocketadm.proxy": "1"}})
    log("Starting it …")
    ports = {"80/tcp": "80", "443/tcp": "443", "443/udp": "443"}
    start = (f"mkdir -p {SITES}; [ -f {SITES}/Caddyfile ] || echo '{IMPORT}' > {SITES}/Caddyfile; "
             f"exec caddy run --config {SITES}/Caddyfile --adapter caddyfile")
    r = await recreate._call("POST", "/containers/create", "Caddy could not be set up", params={"name": CADDY}, json={
        "Image": CADDY_IMAGE, "Entrypoint": ["sh", "-c", start], "Cmd": [], "ExposedPorts": {k: {} for k in ports},
        "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}, "NetworkMode": NETWORK,
                       "Binds": ["pocketadm_proxy_data:/data", "pocketadm_proxy_config:/config"],
                       "PortBindings": {k: [{"HostPort": v}] for k, v in ports.items()}}})
    cid = r.json()["Id"]
    try:
        await recreate._call("POST", f"/containers/{cid}/start", "Caddy did not start")
        await asyncio.sleep(2)
        if not ((await dockerapi.inspect_container(cid)).get("State") or {}).get("Running"):
            raise RuntimeError("Caddy did not stay up: " + (await dockerapi.container_logs(cid, 5)).strip()[-300:])
    except Exception:
        await dockerapi.remove_container(cid, force=True)
        raise


# --------------------------------------------------------- app and network

async def target(container: str) -> dict:
    """What a domain can lead to in this container: its web port."""
    try:
        info = await dockerapi.inspect_container(container)
    except httpx.HTTPStatusError as e:
        raise ValueError("This container does not exist any more") from e
    listed = next((c for c in await dockerapi.list_containers() if c["name"] == info["Name"].lstrip("/")), None)
    if not listed:
        raise ValueError("This container does not exist any more")
    open_ = [p["private"] for p in listed["ports"] if p["type"] == "tcp"]
    exposed = [int(p.split("/")[0]) for p in (info.get("Config") or {}).get("ExposedPorts") or {} if p.endswith("/tcp")]
    ports = [p for p in dict.fromkeys(open_ + sorted(exposed)) if p and p not in home.NOT_WEB]
    return {"container": listed["name"], "ports": ports, "port": ports[0] if ports else 0,
            "domains": [r["domain"] for r in records() if r["container"] == listed["name"]]}


async def _networks(container: str) -> tuple[str, dict]:
    info = await dockerapi.inspect_container(container)
    return (info.get("HostConfig") or {}).get("NetworkMode", ""), (info.get("NetworkSettings") or {}).get("Networks") or {}


async def connect(proxy_name: str, container: str, port: int) -> tuple[str, int, str]:
    """Make sure the proxy reaches the app. Returns the host and port to forward
    to, and the network the app had to join for it ("" if none)."""
    p_mode, p_nets = await _networks(proxy_name)
    mode, nets = await _networks(container)
    if p_mode == "host":
        published = next((p["public"] for c in await dockerapi.list_containers() if c["name"] == container
                          for p in c["ports"] if p["private"] == port), 0)
        if mode != "host" and not published:
            raise ValueError("The proxy uses the server's own network, so the app needs a published port")
        return "127.0.0.1", published or port, ""
    if mode == "host":
        gateway = next((n.get("Gateway") for n in p_nets.values() if n.get("Gateway")), "")
        if not gateway:
            raise ValueError("The proxy cannot reach the server's own network")
        return gateway, port, ""
    if mode.startswith("container:"):
        other = await dockerapi.inspect_container(mode.split(":", 1)[1])
        return await connect(proxy_name, other["Name"].lstrip("/"), port)
    own = set(p_nets) - BUILT_IN
    if own & set(nets):
        return container, port, ""
    if not own:             # a proxy in Docker's default network finds nobody by name
        own = {NETWORK}
        await recreate._call("POST", "/networks/create", "The network could not be created", ok=(409,),
                             json={"Name": NETWORK, "Driver": "bridge"})
        await _join(NETWORK, proxy_name)
    network = NETWORK if NETWORK in own else sorted(own)[0]
    await _join(network, container)
    return container, port, network


async def _join(network: str, container: str) -> None:
    await recreate._call("POST", f"/networks/{network}/connect", f"{container} could not join the proxy's network",
                         json={"Container": container})


async def _leave(network: str, container: str) -> None:
    await dockerapi.client().post(f"/networks/{network}/disconnect", json={"Container": container})


async def heal() -> None:
    """Put back links that went missing because a container was created anew."""
    rows = [r for r in records() if r.get("network")]
    if not rows:
        return
    p = await proxy()
    running = {c["name"] for c in await dockerapi.list_containers(all_=False)}
    if p["container"] in running and any(r["network"] == NETWORK for r in rows) and NETWORK not in (await _networks(p["container"]))[1]:
        await _join(NETWORK, p["container"])
    for r in rows:
        if r["container"] in running and r["network"] not in (await _networks(r["container"]))[1]:
            await _join(r["network"], r["container"])


# -------------------------------------------------------------------- DNS

def _resolve(domain: str) -> list[str]:
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)})
    except OSError:
        return []


async def check(domain: str) -> dict:
    """Does the domain lead here? The address to compare with comes from the
    server itself, or from its other domains, so nobody has to be asked."""
    domain = clean_domain(domain)
    points_to = await asyncio.to_thread(_resolve, domain)
    others = [d["domain"] for d in await home.domains(await dockerapi.list_containers())
              if d.get("enabled") and d["domain"] != domain and "*" not in d["domain"]][:6]
    here = {a for a in (hostnet.public_ipv4(), *hostnet.public_ipv6()) if a}
    for ips in await asyncio.gather(*(asyncio.to_thread(_resolve, d) for d in others)):
        here |= set(ips)
    ok = None if not points_to or not here else bool(here & set(points_to))
    if not points_to:
        text = f"{domain} does not exist yet. Create it where you manage your domain" + \
               (f", leading to {sorted(here, key=lambda a: ':' in a)[0]}." if here else ", leading to this server's address.")
    elif ok is False:
        text = f"{domain} leads to {points_to[0]}, and your server is at {sorted(here, key=lambda a: ':' in a)[0]}."
    elif ok:
        text = f"{domain} leads to this server."
    else:
        text = f"{domain} leads to {points_to[0]}. Make sure that is your router or server."
    return {"domain": domain, "resolves": bool(points_to), "ok": ok, "text": text}


async def suggestions() -> list[str]:
    """The domains this server already has, so only the first part is typed."""
    count: dict[str, int] = {}
    for d in await home.domains(await dockerapi.list_containers()):
        base = d["domain"].partition(".")[2] if d["domain"].count(".") > 1 else d["domain"]
        if "." in base:
            count[base] = count.get(base, 0) + 1
    return sorted(count, key=lambda b: -count[b])[:5]


# ------------------------------------------------------------- doing it

async def publish(domain: str, container: str, port: int, log: Log) -> dict:
    domain = clean_domain(domain)
    async with _lock:
        container = (await target(container))["container"]      # its name, also when an id came in
        if any(r["domain"] == domain for r in records()):
            raise ValueError(f"{domain} is already in use")
        p = await proxy()
        if p["needs"]:
            raise ValueError("The reverse proxy is not ready yet")
        host, to_port, network = await connect(p["container"], container, port)
        if network:
            log(f"{container} joined the proxy's network ({network})")
        record = {"domain": domain, "container": container, "port": port, "network": network, "kind": p["kind"], "time": time.time()}
        try:
            record |= await (_npm_publish if p["kind"] == "npm" else _caddy_publish)(p, domain, host, to_port, log)
        except Exception:
            if network and not any(r["container"] == container for r in records()):
                await _leave(network, container)
            raise
        _save([*records(), record])
    await _wait_until_it_answers(domain, log)
    return record


async def _wait_until_it_answers(domain: str, log: Log) -> None:
    """A look from here. A home router may not let the server see itself from
    outside, so silence is not an error."""
    log(f"Opening https://{domain} …")
    said, end = "", time.monotonic() + 45
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        while time.monotonic() < end:
            try:
                r = await client.get(f"https://{domain}/")
                if r.status_code in (502, 503, 504):
                    said = f"The proxy answers, but the app does not yet ({r.status_code}). Is this its web port?"
                else:
                    return log(f"✓ It answers ({r.status_code}), with a valid certificate")
            except httpx.HTTPError as e:
                said = f"It does not answer from here yet ({str(e)[:120] or type(e).__name__}). A new domain or certificate can take some minutes."
            await asyncio.sleep(4)
    log(said)


async def remove(domain: str) -> None:
    async with _lock:
        rows = records()
        record = next((r for r in rows if r["domain"] == domain), None)
        if not record:
            raise ValueError("This address was not set up here")
        p = await proxy()
        if p["kind"] == record["kind"]:
            await (_npm_remove if p["kind"] == "npm" else _caddy_remove)(p, record)
        elif any(("nginx-proxy-manager" if record["kind"] == "npm" else "caddy") in c["image"] for c in await dockerapi.list_containers()):
            raise ValueError("The reverse proxy this address was set up with is stopped. Start it, or the address comes back with it.")
        # a proxy that is gone took the address with it
        rest = [r for r in rows if r is not record]
        if record["network"] and not any(r["container"] == record["container"] for r in rest):
            await _leave(record["network"], record["container"])
        _save(rest)


def start_job(domain: str, container: str, port: int, app: str) -> jobs.Job:
    async def work(job: jobs.Job) -> None:
        from . import audit
        try:
            await publish(domain, container, port, job.log)
        except (ValueError, RuntimeError) as e:
            audit.record("publish", target=domain, detail=str(e)[:200], status="error")
            return job.finish(False, f"✗ {e}")
        audit.record("publish", target=domain, detail=app)
        job.finish(True, f"✓ https://{domain}")
    title = f"Publish {app} at {domain}"
    return jobs.running(title) or jobs.start(title, "publish", work)


def start() -> None:
    tasks.every(60, heal, "proxy links", first=20)
