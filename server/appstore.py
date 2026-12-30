"""One-click app deployments: catalog templates -> docker compose projects.

Each installed app lives in DATA_DIR/apps/<id>/docker-compose.yml and runs as
compose project 'helmsman-<id>', so Helmsman can cleanly manage its lifecycle.
"""
import asyncio
import json
import re
import secrets
import shutil
import time
from pathlib import Path

import httpx

from . import config, dockerapi, home, hostnet, store

CATALOG_FILE = Path(__file__).parent / "catalog.json"
APPS_DIR = config.DATA_DIR / "apps"
REMOTE_CACHE = config.DATA_DIR / "catalog-remote.json"
REMOTE_TTL = 24 * 3600


def catalog() -> list[dict]:
    """Built-in catalog merged with the remote one (remote wins on id clashes,
    new remote apps are appended) — so the store grows without image updates."""
    apps = {a["id"]: a for a in json.loads(CATALOG_FILE.read_text())["apps"]}
    rc = _load_remote_cache()
    if rc and rc.get("url") == config.get_catalog_url():
        for a in rc.get("apps", []):
            apps[a["id"]] = {**a, "remote": True}
    return list(apps.values())


# ------------------------------------------------------------ remote catalog

def _load_remote_cache() -> dict | None:
    try:
        return json.loads(REMOTE_CACHE.read_text()) if REMOTE_CACHE.exists() else None
    except Exception:
        return None


def _valid_app(a) -> bool:
    """Only accept remote entries that look like real catalog apps."""
    return (isinstance(a, dict)
            and isinstance(a.get("id"), str) and re.fullmatch(r"[a-z0-9-]{1,40}", a["id"])
            and isinstance(a.get("name"), str) and a["name"].strip()
            and isinstance(a.get("compose"), str) and "services:" in a["compose"]
            and isinstance(a.get("fields", []), list)
            and all(isinstance(f, dict) and isinstance(f.get("key"), str)
                    for f in a.get("fields", [])))


def catalog_info() -> dict:
    url = config.get_catalog_url()
    rc = _load_remote_cache()
    fresh = bool(rc and rc.get("url") == url)
    return {"url": url, "enabled": bool(url),
            "remote_count": len(rc.get("apps", [])) if fresh else 0,
            "fetched": rc.get("time") if fresh else None,
            "error": rc.get("error", "") if fresh else ""}


async def refresh_remote(force: bool = False) -> dict:
    """Fetch the remote catalog (if configured and stale). Never raises —
    a broken remote just leaves the built-in catalog in place."""
    url = config.get_catalog_url()
    if not url:
        return catalog_info()
    rc = _load_remote_cache()
    if not force and rc and rc.get("url") == url and \
            time.time() - rc.get("time", 0) < REMOTE_TTL:
        return catalog_info()
    entry = {"time": time.time(), "url": url, "apps": [], "error": ""}
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            data = r.json()
        entry["apps"] = [a for a in data.get("apps", []) if _valid_app(a)][:200]
    except Exception as e:
        entry["error"] = f"{type(e).__name__}: {e}"[:200]
        if rc and rc.get("url") == url:      # keep last good apps on failure
            entry["apps"] = rc.get("apps", [])
    store.write_json(REMOTE_CACHE, entry)
    return catalog_info()


async def remote_refresher() -> None:
    """Background task: keep the remote catalog reasonably fresh."""
    await asyncio.sleep(20)
    while True:
        try:
            await refresh_remote()
        except Exception:
            pass
        await asyncio.sleep(6 * 3600)


def get_app(app_id: str) -> dict | None:
    return next((a for a in catalog() if a["id"] == app_id), None)


# --------------------------------------------------------------- installing

SECRET = re.compile(r"PASSWORD|SECRET|TOKEN", re.I)
STEADY = 6                  # seconds an app without a health check has to stay up
SETTLE = 90                 # how long a health check may take before we stop watching
_busy: set[str] = set()     # apps being installed or removed right now


class PortTaken(ValueError):
    """Another program already uses the port; `free` is one that is not used."""

    def __init__(self, key: str, port: int, by: str, free: int):
        super().__init__(f"Port {port} is already used by {by or 'another program'}. Port {free} is free.")
        self.key, self.free = key, free


def _dir(app_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]{1,40}", app_id):
        raise ValueError(f"Unknown app: {app_id}")
    return APPS_DIR / app_id


def saved_values(app_id: str) -> dict:
    """What was entered at an earlier install. An app's database keeps its old
    password, so installing it again needs the same one."""
    kept = store.read_json(_dir(app_id) / "values.json", None)
    if kept is not None:
        return kept
    # installed before the values were kept: read them back out of its file
    compose, app = _dir(app_id) / "docker-compose.yml", get_app(app_id)
    return _values_in(compose.read_text(), app["compose"]) if app and compose.exists() else {}


def _values_in(text: str, template: str) -> dict:
    found: dict[str, str] = {}
    for line in template.splitlines():
        parts = re.split(r"\{\{(\w+)\}\}", line)
        keys = parts[1::2]
        if not keys or len(set(keys)) != len(keys):
            continue
        pattern = "".join(f"(?P<{p}>.+?)" if i % 2 else re.escape(p) for i, p in enumerate(parts))
        m = re.search(f"^{pattern}$", text, re.M)
        if m:
            found = {**m.groupdict(), **found}
    return found


def is_installed(app_id: str) -> bool:
    return (_dir(app_id) / "docker-compose.yml").exists()


def offer() -> list[dict]:
    """The catalog as the install dialog needs it: the values of an earlier
    install, a password nobody else has, and a port that is free."""
    taken = hostnet.listening()
    out = []
    for app in catalog():
        installed_, old = is_installed(app["id"]), saved_values(app["id"])
        fields = []
        for f in app.get("fields", []):
            f = {**f, "secret": bool(SECRET.search(f["key"]))}
            default = str(f.get("default", ""))
            if old.get(f["key"]):
                default = old[f["key"]]
            elif f["secret"]:
                default = secrets.token_hex(12)
            elif f["key"].endswith("PORT") and default.isdigit():
                default = str(hostnet.free_port(int(default), taken))
            fields.append({**f, "default": default})
        out.append({**app, "fields": fields, "access": old.get("ACCESS", ""),
                    "kept_data": bool(old) and not installed_})
    return out


def _validate_value(key: str, value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"{key} must not be empty")
    # No newlines/quotes — values are substituted into YAML
    if re.search(r"[\n\r\"'`$]", value):
        raise ValueError(f"{key} contains invalid characters")
    if key.endswith("PORT") and not (value.isdigit() and 0 < int(value) < 65536):
        raise ValueError(f"{key} must be a number between 1 and 65535")
    return value


def render(app: dict, values: dict[str, str], access: str = "", kept: dict | None = None) -> tuple[str, dict]:
    """The compose file for these values. `access`: "network" lets other devices
    open the app's port, "server" keeps it to the server itself (a reverse proxy
    in front, or a domain through PocketADM)."""
    text, used, kept = app["compose"], {}, kept or {}
    access = access or kept.get("ACCESS", "")
    if access in ("network", "server"):
        bind = "0.0.0.0" if access == "network" else "127.0.0.1"
        text = re.sub(r'(- "?)(?:[\d.]+:)?\{\{PORT\}\}:', rf"\g<1>{bind}:{{{{PORT}}}}:", text)
        used["ACCESS"] = access
    for field in app.get("fields", []):
        key, default = field["key"], str(field.get("default", ""))
        used[key] = _validate_value(key, str(values.get(key, kept.get(key, default))))
        if SECRET.search(key) and used[key] == default and kept.get(key) != default:
            raise ValueError(f"{field.get('label', key)}: this one is printed in the public app list. "
                             "Please choose your own.")
        text = text.replace("{{" + key + "}}", used[key])
    return text, used


async def _check_ports(app_id: str, app: dict, used: dict) -> None:
    project = f"helmsman-{app_id}"
    owner = {p["public"]: c for c in await dockerapi.list_containers(all_=True)
             if c["state"] == "running" for p in c["ports"]}
    taken = hostnet.listening() | set(owner)
    for f in app.get("fields", []):
        if not f["key"].endswith("PORT"):
            continue
        port = int(used[f["key"]])
        c = owner.get(port)
        if port in taken and not (c and c["compose_project"] == project):
            raise PortTaken(f["key"], port, c["name"] if c else "", hostnet.free_port(port + 1, taken))


# what compose prints for every layer of an image, many times a second
_CHATTER = re.compile(r"\b(Downloading|Extracting|Waiting|Verifying Checksum|Pulling fs layer|"
                      r"Download complete|Pull complete|Already exists)\b")


async def _compose(app_id: str, *args: str, timeout: int = 600, log=None) -> str:
    """Run `docker compose` for an app; `log` gets the output while it runs."""
    proc = await asyncio.create_subprocess_exec(
        "docker", "compose", "--progress", "plain", "-p", f"helmsman-{app_id}", *args,
        cwd=_dir(app_id), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        limit=1 << 20)
    lines: list[str] = []

    async def read() -> None:
        while raw := await proc.stdout.readline():
            line = raw.decode("utf-8", "replace").strip()
            if line:
                lines.append(line)
                del lines[:-200]
                if log and not _CHATTER.search(line) and line not in lines[-6:-1]:
                    log("  " + line[:300])
        await proc.wait()

    try:
        await asyncio.wait_for(read(), timeout)
    except BaseException:       # too slow, or PocketADM is stopping
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    text = "\n".join(lines)[-4000:]
    if proc.returncode != 0:
        raise RuntimeError(_plain(text))
    return text


def _plain(text: str) -> str:
    """The sentence that matters out of what compose printed."""
    m = re.search(r"Bind for \S*?:(\d+) failed|listen tcp\S* \S*?:(\d+): bind: address already in use", text)
    if m:
        return f"Port {m.group(1) or m.group(2)} is already used by another program."
    for hint, plain in {
        "no matching manifest": "This app is not available for this server's processor.",
        "toomanyrequests": "Docker Hub refuses more downloads right now (its rate limit). Try again in a few hours.",
        "no space left on device": "The disk is full.",
    }.items():
        if hint in text:
            return plain
    return text


async def _members(app_id: str) -> list[dict]:
    return [c for c in await dockerapi.list_containers(all_=True) if c["compose_project"] == f"helmsman-{app_id}"]


async def _settles(app_id: str, log) -> None:
    """Wait until every container of the app runs steadily (or is healthy).
    Raises, with the app's own last words in the log, when one does not."""
    began, steady_since, told = time.monotonic(), None, False
    while True:
        members = await _members(app_id)
        crashed = next((c for c in members if c["state"] in ("restarting", "dead") or
                        (c["state"] == "exited" and not c["status"].startswith("Exited (0)"))), None)
        if crashed:
            words = await dockerapi.container_logs(crashed["id"], tail=15)
            for line in words.splitlines()[-15:]:
                log("  " + re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)[:300])
            raise RuntimeError(f"{crashed['name']} does not stay up. Its last lines are above.")
        starting = any(c["health"] == "starting" for c in members)
        if members and not starting and all(c["state"] in ("running", "exited") for c in members):
            steady_since = steady_since or time.monotonic()
            if time.monotonic() - steady_since >= STEADY:
                for c in members:
                    if c["health"] == "unhealthy":
                        log(f"{c['name']} runs, but reports a problem. Its log may tell why.")
                return
        else:
            steady_since = None
        if time.monotonic() - began > SETTLE:
            log("The app is still starting. The first time can take a few more minutes.")
            return
        if starting and not told:
            told = True
            log("Waiting for the app to report that it is ready …")
        await asyncio.sleep(1)


async def volumes(app_id: str) -> list[str]:
    """The Docker volumes that hold this app's data, also after an uninstall."""
    r = await dockerapi.client().get("/volumes", params={
        "filters": json.dumps({"label": [f"com.docker.compose.project=helmsman-{app_id}"]})})
    r.raise_for_status()
    return sorted(v["Name"] for v in r.json().get("Volumes") or [])


async def precheck(app_id: str, values: dict[str, str], access: str = "") -> dict:
    """The app, if these values can be installed; raises with the reason if not."""
    app = get_app(app_id)
    if not app:
        raise ValueError(f"Unknown app: {app_id}")
    await _check_ports(app_id, app, render(app, values, access, saved_values(app_id))[1])
    return app


async def install(app_id: str, values: dict[str, str], access: str = "", log=None) -> str:
    """Install an app, or change the settings of an installed one. When it does
    not start, everything is as it was before."""
    app = await precheck(app_id, values, access)
    if app_id in _busy:
        raise ValueError(f"{app['name']} is already being installed or removed")
    _busy.add(app_id)
    try:
        text, used = render(app, values, access, saved_values(app_id))
        return await _install(app_id, app, text, used, log or (lambda line: None))
    finally:
        _busy.discard(app_id)


async def _install(app_id: str, app: dict, text: str, used: dict, log) -> str:
    folder = _dir(app_id)
    fresh_folder = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    compose, values_file, coming = folder / "docker-compose.yml", folder / "values.json", folder / "next.yml"
    before = {f: f.read_text() if f.exists() else None for f in (compose, values_file)}
    had_data = await volumes(app_id)

    # download first: until that worked, nothing that runs is touched
    store.write_atomic(coming, text)
    try:
        log(f"Downloading {app['name']} …")
        await _compose(app_id, "-f", coming.name, "pull", log=log, timeout=1800)
    except Exception as e:
        coming.unlink(missing_ok=True)
        if fresh_folder:
            folder.rmdir()
        if isinstance(e, asyncio.TimeoutError):
            raise RuntimeError("The download took too long. Is the internet connection slow right now?") from e
        raise

    try:
        coming.replace(compose)
        store.write_json(values_file, used)
        log("Starting …")
        out = await _compose(app_id, "up", "-d", log=log)
        await _settles(app_id, log)
        return out
    except Exception as e:
        log("Putting everything back as it was …" if before[compose] else "Cleaning up …")
        try:
            await _undo(app_id, before, had_data)
        except Exception as again:  # noqa: BLE001 — the first error is the one to show
            log(f"That did not work either: {again}")
        if isinstance(e, asyncio.TimeoutError):
            raise RuntimeError("The app did not start in time.") from e
        raise


async def _undo(app_id: str, before: dict, had_data: list[str]) -> None:
    compose, values_file = before
    if before[compose] is not None:         # it ran with other settings until now
        store.write_atomic(compose, before[compose])
        await _compose(app_id, "up", "-d", timeout=180)
    else:                                   # data of an earlier install stays
        await _compose(app_id, "down", *([] if had_data else ["-v"]), timeout=180)
        compose.unlink()
    if before[values_file] is not None:
        store.write_atomic(values_file, before[values_file])
    elif not had_data:
        values_file.unlink(missing_ok=True)
        if before[compose] is None:
            compose.parent.rmdir()


async def uninstall(app_id: str, remove_data: bool = False) -> str:
    """Take an app away. Its data stays, together with the values needed to use
    it again, unless `remove_data` says otherwise. With it, also the data that an
    earlier uninstall left behind goes."""
    folder = _dir(app_id)
    compose = folder / "docker-compose.yml"
    if not compose.exists() and not (remove_data and folder.exists()):
        raise ValueError("App is not installed")
    if app_id in _busy:
        raise ValueError("This app is being installed or removed right now")
    _busy.add(app_id)
    try:
        out = ""
        if compose.exists():
            store.write_json(folder / "values.json", saved_values(app_id))
            out = await _compose(app_id, "down", "--remove-orphans", *(["-v"] if remove_data else []))
            compose.unlink()
        if remove_data:
            for name in await volumes(app_id):
                r = await dockerapi.client().delete(f"/volumes/{name}")
                if r.status_code not in (204, 404):
                    raise RuntimeError(f"The data in {name} could not be deleted: {r.json().get('message', r.text)}")
            shutil.rmtree(folder)
        return out
    finally:
        _busy.discard(app_id)


def _detect_patterns(app: dict) -> list[str]:
    """Image substrings that identify an app, e.g. 'portainer/portainer-ce'.
    Catalog entries can override with a 'detect' list; default = the image
    repos from the compose template (without registry host and tag)."""
    if app.get("detect"):
        return [d.lower() for d in app["detect"]]
    pats = []
    for m in re.finditer(r"^\s*image:\s*(\S+)", app.get("compose", ""), re.M):
        ref = m.group(1).split("@")[0]
        if ":" in ref.rsplit("/", 1)[-1]:
            ref = ref.rsplit(":", 1)[0]
        parts = ref.split("/")
        # drop registry host (docker.n8n.io/…, lscr.io/…) but keep org/name
        if len(parts) > 1 and ("." in parts[0] or parts[0] == "localhost"):
            parts = parts[1:]
        pats.append("/".join(parts).lower())
    return pats


def _normalize_image(ref: str) -> str:
    """'lscr.io/linuxserver/code-server:4.9' -> 'linuxserver/code-server'."""
    ref = ref.split("@")[0].lower()
    if ":" in ref.rsplit("/", 1)[-1]:
        ref = ref.rsplit(":", 1)[0]
    parts = ref.split("/")
    if len(parts) > 1 and ("." in parts[0] or parts[0] == "localhost"):
        parts = parts[1:]
    return "/".join(parts)


def _image_matches(pattern: str, image: str) -> bool:
    """Precise match: org/name patterns need exact equality; bare names match
    the image basename (also with -variant suffixes like grafana-oss)."""
    norm = _normalize_image(image)
    if "/" in pattern:
        return norm == pattern
    base = norm.rsplit("/", 1)[-1]
    return base == pattern or base.startswith(pattern + "-")


def _is_image_id(image: str) -> bool:
    """True for untagged references like 'd8a7bc55027e' or 'sha256:…' — docker
    shows these when the tag moved to a newer image after a pull."""
    ref = image.removeprefix("sha256:")
    return bool(re.fullmatch(r"[0-9a-f]{12,64}", ref))


GENERIC_NAME_PARTS = {"server", "app", "web", "api", "service", "docker", "ce"}


def _name_matches(pattern: str, container: dict) -> bool:
    """Fallback when the image reference is unusable (bare image ID):
    match the app by container name / compose service, e.g. app 'nextcloud'
    ↔ containers 'nextcloud', 'nextcloud-cron', 'nextcloud-db'. Generic parts
    ('server' in vaultwarden/server) never identify an app by themselves."""
    keys = {p for p in (pattern.rsplit("/", 1)[-1], pattern.split("/", 1)[0])
            if p and p not in GENERIC_NAME_PARTS}
    for cand in (container.get("name", ""), container.get("compose_service", "")):
        cand = cand.lower()
        for key in keys:
            if cand == key or cand.startswith(key + "-") or cand.endswith("-" + key):
                return True
    return False


# helper images that appear in many stacks and must not identify an app
GENERIC_IMAGES = ("mariadb", "mysql", "postgres", "redis", "mongo", "alpine",
                  "busybox", "debian", "ubuntu", "python", "node", "nginx")


def _main(containers: list[dict]) -> str:
    """The container with the app's page: the one that publishes a port."""
    return next((c["name"] for c in containers if c["ports"]), containers[0]["name"] if containers else "")


async def installed() -> dict[str, dict]:
    """Map app_id -> install status for every catalog app.

    source 'helmsman'  — deployed by us as compose project helmsman-<id>
    source 'external'  — matching containers exist on the server but were
                         installed some other way (docker run, own compose …)
    """
    result: dict[str, dict] = {}
    deployed = {d.name for d in APPS_DIR.iterdir() if (d / "docker-compose.yml").exists()} \
        if APPS_DIR.exists() else set()
    try:
        containers = await dockerapi.list_containers(all_=True)
    except Exception:
        containers = []

    for app in catalog():
        app_id = app["id"]
        if app_id in deployed:
            project = f"helmsman-{app_id}"
            app_containers = [c for c in containers if c["compose_project"] == project]
            result[app_id] = {
                "source": "helmsman",
                "running": any(c["state"] == "running" for c in app_containers),
                "containers": [c["name"] for c in app_containers],
                "main": _main(app_containers),
                "ports": sorted({p["public"] for c in app_containers for p in c["ports"]}),
                "port": home.web_port(app_containers),
            }
            continue
        # external detection by image match (skip helper images like mariadb)
        pats = [p for p in _detect_patterns(app)
                if p.rsplit("/", 1)[-1] not in GENERIC_IMAGES]
        matches = []
        for c in containers:
            if c["compose_project"].startswith("helmsman-"):
                continue
            if any(_image_matches(p, c["image"]) for p in pats):
                matches.append(c)
            elif _is_image_id(c["image"]) and any(_name_matches(p, c) for p in pats):
                matches.append(c)
        if matches:
            result[app_id] = {
                "source": "external",
                "running": any(c["state"] == "running" for c in matches),
                "containers": [c["name"] for c in matches],
                "main": _main(matches),
                "ports": sorted({p["public"] for c in matches for p in c["ports"]}),
                "port": home.web_port(matches),
            }
    return result
