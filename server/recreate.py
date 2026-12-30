"""Give a container a new image without losing anything that made it that container.

Docker cannot swap the image of a container, so an update means building a new
one from the old one's settings. Two things are easy to get wrong there:

- `docker inspect` shows the settings mixed with the *old image's* defaults. Taken
  over as they are, the new version runs with the old version's start command,
  environment and labels. So everything that only repeats the image is left out.
- Some of a container's identity lives outside its settings: anonymous volumes
  (its data, if the compose file names none), fixed addresses, and other
  containers that share its network by id.

The new container is created before the old one is touched, and the old one is
only removed once the new one has stayed up. If it does not, the old one is put
back and started, and the job says what the new one had to say.
"""
from __future__ import annotations

import asyncio
import copy
import re
import secrets
import sys
import time
from typing import Callable

from . import dockerapi

SETTLE = 45             # how long a new container may take before we stop watching
STEADY = 8              # without a health check: seconds it has to stay up
Log = Callable[[str], None]


class Crashed(RuntimeError):
    """The new container did not stay up; the previous one is back."""


# ------------------------------------------------------------- the settings

def _own(values: dict | None, defaults: dict | None) -> dict:
    return {k: v for k, v in (values or {}).items() if (defaults or {}).get(k, _MISSING) != v}


_MISSING = object()


def own_config(cfg: dict, image_cfg: dict | None) -> dict:
    """The part of a container's Config that somebody chose, without what it
    merely inherited from its image."""
    cfg = copy.deepcopy(cfg)
    for key in ("Image", "OnBuild", "ArgsEscaped", "AttachStdin", "AttachStdout", "AttachStderr"):
        cfg.pop(key, None)
    img = image_cfg or {}
    if not img:
        return {k: v for k, v in cfg.items() if v is not None}
    # a chosen entrypoint makes Docker ignore the image's command, so a command
    # next to one is always a choice
    if (cfg.get("Entrypoint") or None) == (img.get("Entrypoint") or None):
        cfg.pop("Entrypoint", None)
        if (cfg.get("Cmd") or None) == (img.get("Cmd") or None):
            cfg.pop("Cmd", None)
    inherited = set(img.get("Env") or [])
    cfg["Env"] = [e for e in cfg.get("Env") or [] if e not in inherited]
    for key in ("Labels", "Volumes", "ExposedPorts"):
        cfg[key] = _own(cfg.get(key), img.get(key))
    for key in ("WorkingDir", "User", "StopSignal", "Shell", "Healthcheck"):
        if (cfg.get(key) or None) == (img.get(key) or None):
            cfg.pop(key, None)
    return {k: v for k, v in cfg.items() if v is not None}


def _targets(host: dict) -> set[str]:
    """Paths in the container something is mounted at by the settings."""
    out = {b.split(":")[1] for b in host.get("Binds") or [] if ":" in b}
    out |= {m.get("Target", "") for m in host.get("Mounts") or [] if m.get("Source")}
    return out | set(host.get("Tmpfs") or {})


def keep_volumes(host: dict, mounts: list[dict]) -> list[str]:
    """Hand over volumes that no setting names: without this an app that never
    named its volume would come back empty. Changes `host`, returns the paths."""
    named = _targets(host)
    kept = []
    by_target = {m.get("Destination"): m for m in mounts if m.get("Type") == "volume" and m.get("Name")}
    for m in host.get("Mounts") or []:
        found = by_target.get(m.get("Target"))
        if m.get("Type") == "volume" and not m.get("Source") and found:
            m["Source"] = found["Name"]
            kept.append(m["Target"])
    for target, m in by_target.items():
        if target not in named and target not in kept:
            host["Binds"] = [*(host.get("Binds") or []),
                             f"{m['Name']}:{target}{'' if m.get('RW', True) else ':ro'}"]
            kept.append(target)
    return kept


def rewire(host: dict, ids: dict[str, str]) -> None:
    """Point "shares the network of container X" at X's successor."""
    for key in ("NetworkMode", "PidMode", "IpcMode"):
        kind, _, ref = (host.get(key) or "").partition(":")
        if kind == "container" and ref in ids:
            host[key] = f"container:{ids[ref]}"
    if host.get("VolumesFrom"):
        host["VolumesFrom"] = [":".join([ids.get(v.split(":")[0], v.split(":")[0]), *v.split(":")[1:]])
                               for v in host["VolumesFrom"]]


def endpoint(net: dict, cid: str) -> dict:
    """How a container was attached to a network: aliases, a fixed address."""
    out: dict = {"Aliases": [a for a in net.get("Aliases") or [] if a != cid[:12]]}
    if net.get("IPAMConfig"):
        out["IPAMConfig"] = net["IPAMConfig"]
    for key in ("Links", "DriverOpts", "GwPriority"):
        if net.get(key):
            out[key] = net[key]
    return out


def build_spec(old: dict, image_cfg: dict | None, image: str,
               ids: dict[str, str] | None = None) -> tuple[dict, dict, list[str]]:
    """(body for the create call, further networks to join, volumes handed over)"""
    cfg = own_config(old.get("Config") or {}, image_cfg)
    host = copy.deepcopy(old.get("HostConfig") or {})
    kept = keep_volumes(host, old.get("Mounts") or [])
    rewire(host, ids or {})
    mode = host.get("NetworkMode") or ""
    shares_network = mode.startswith("container:")
    if shares_network or cfg.get("Hostname") == old["Id"][:12]:
        cfg.pop("Hostname", None)              # not chosen: Docker made it up
    if shares_network:
        for key in ("ExposedPorts", "MacAddress", "Domainname"):
            cfg.pop(key, None)
        for key in ("PortBindings", "PublishAllPorts", "Dns", "DnsOptions", "DnsSearch",
                    "ExtraHosts", "Links"):
            host.pop(key, None)
    elif (host.get("UTSMode") or "") == "host":
        cfg.pop("Hostname", None)
        cfg.pop("Domainname", None)
    body = {**cfg, "Image": image, "HostConfig": host}
    networks = {} if shares_network or mode in ("host", "none") else \
        {n: endpoint(e or {}, old["Id"]) for n, e in
         ((old.get("NetworkSettings") or {}).get("Networks") or {}).items()}
    first = mode if mode in networks else next(iter(networks), None)
    if first:
        body["NetworkingConfig"] = {"EndpointsConfig": {first: networks.pop(first)}}
    return body, networks, kept


# ------------------------------------------------------------- doing it

async def _call(method: str, path: str, what: str, ok: tuple[int, ...] = (), **kwargs):
    r = await dockerapi.client().request(method, path, **kwargs)
    if r.status_code >= 400 and r.status_code not in ok:
        try:
            reason = r.json().get("message") or r.text
        except ValueError:
            reason = r.text
        raise RuntimeError(f"{what}: {reason[:300]}")
    return r


async def _settle(cid: str, log: Log) -> None:
    """Watch a fresh container until it is healthy or has stayed up for a bit."""
    began = steady_from = time.monotonic()
    shown, seen = "", 0
    while True:
        d = await dockerapi.inspect_container(cid)
        state = d.get("State") or {}
        status, health = state.get("Status", "?"), (state.get("Health") or {}).get("Status", "")
        now = f"{status}{' / ' + health if health else ''}"
        if now != shown:
            log(f"  {now}")
            shown = now
        # one restart is allowed: some apps ask for it after migrating their data
        restarts = d.get("RestartCount") or 0
        if status in ("exited", "dead") or restarts >= 2:
            code = state.get("ExitCode")
            raise Crashed(state.get("Error") or f"it stopped right after starting (exit code {code})")
        if restarts > seen:
            seen, steady_from = restarts, time.monotonic()
        waited = time.monotonic() - began
        if health == "healthy" or (not health and status == "running"
                                   and time.monotonic() - steady_from >= STEADY):
            return
        if waited >= SETTLE:
            log(f"  still {health or status} after {SETTLE}s — that can be normal for big apps")
            return
        await asyncio.sleep(1.5)


async def runs(name: str, image_id: str, ref: str) -> bool:
    """Whether a container already is where an update or rollback wants it: one
    that shares another's network has been replaced along with that one."""
    d = await dockerapi.inspect_container(name)
    return bool(image_id) and d.get("Image") == image_id and (d.get("Config") or {}).get("Image") == ref


async def _last_words(cid: str) -> list[str]:
    try:
        text = await dockerapi.container_logs(cid, tail=12)
    except Exception:  # noqa: BLE001 — a missing log must not hide the failure
        return []
    return [re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)[:300] for line in text.splitlines() if line.strip()]


async def _sharing(cid: str) -> list[dict]:
    """Containers that use this one's network, processes or volumes."""
    out = []
    for c in await dockerapi.list_containers(all_=True):
        d = await dockerapi.inspect_container(c["id"])
        host = d.get("HostConfig") or {}
        refs = [(host.get(k) or "").partition("container:")[2] for k in ("NetworkMode", "PidMode", "IpcMode")]
        refs += [v.split(":")[0] for v in host.get("VolumesFrom") or []]
        if d["Id"] != cid and cid in refs:
            out.append(d)
    return out


async def recreate(cid: str, log: Log, image: str | None = None,
                   ids: dict[str, str] | None = None, propagation: str = "") -> str:
    """Replace a container by one on the current image of its tag (or `image`).
    `propagation`: how it sees drives that are mounted on the server later.
    Returns the new id. Raises Crashed when the new one does not stay up; then,
    and after every other failure, the old one runs again."""
    old = await dockerapi.inspect_container(cid)
    old_id, name = old["Id"], old.get("Name", "").lstrip("/")
    host = old.get("HostConfig") or {}
    was_running = bool((old.get("State") or {}).get("Running"))
    one_off = bool(host.get("AutoRemove"))         # Docker deletes it when it stops
    image = image or (old.get("Config") or {}).get("Image", "")
    was = await dockerapi.inspect_image(old.get("Image", ""))
    body, networks, kept = build_spec(old, (was or {}).get("Config"), image, ids)
    if propagation:
        body["HostConfig"]["Binds"] = [f"/:/host:{propagation}" if b == "/:/host" else b
                                       for b in body["HostConfig"].get("Binds") or []]
    if not was:
        log("  The old image is gone, so its built-in defaults are carried over with the settings")
    if kept:
        log(f"  Taking its unnamed volume{'s' if len(kept) > 1 else ''} along: {', '.join(kept)}")

    # everything that can be wrong with the settings shows here, before the
    # running container is touched
    mark = secrets.token_hex(3)
    r = await _call("POST", "/containers/create", "Docker refused the new container",
                    params={"name": f"{name}-new-{mark}"}, json=body)
    new_id = r.json()["Id"]
    aside = f"{name}-old-{mark}"
    renamed = False
    stopped = False
    try:
        for net, how in networks.items():
            await _call("POST", f"/networks/{net}/connect", f"could not join network {net}",
                        json={"Container": new_id, "EndpointConfig": how})
        if was_running:
            log(f"  Stopping {name} …")
            grace = (old.get("Config") or {}).get("StopTimeout") or 20
            stopped = True
            await _call("POST", f"/containers/{old_id}/stop", f"could not stop {name}",
                        ok=(404,) if one_off else (), params={"t": grace}, timeout=grace + 60)
        if not one_off:
            await _call("POST", f"/containers/{old_id}/rename", "could not make room for the new container",
                        params={"name": aside})
            renamed = True
        for attempt in range(20):                  # a one-off needs a moment to vanish
            r = await _call("POST", f"/containers/{new_id}/rename", "could not name the new container",
                            ok=(409,) if one_off and attempt < 19 else (), params={"name": name})
            if r.status_code < 400:
                break
            await asyncio.sleep(0.5)
        if was_running:
            log(f"  Starting {name} …")
            await _call("POST", f"/containers/{new_id}/start", "the new container did not start")
            await _settle(new_id, log)
    except BaseException as e:
        words = await _last_words(new_id) if isinstance(e, Crashed) else []
        await _call("DELETE", f"/containers/{new_id}", "cleanup", ok=(404, 409), params={"force": "true"})
        if one_off and stopped:
            log("⚠ The old container was a one-off that Docker deletes on stop — it cannot be put back")
            raise
        if renamed:
            await _call("POST", f"/containers/{old_id}/rename", f"could not give {name} its name back",
                        params={"name": name})
        if stopped:
            await _call("POST", f"/containers/{old_id}/start", f"could not start the old {name} again",
                        ok=(304,))
            for other in await _sharing(old_id):       # they lost its network meanwhile
                if (other.get("State") or {}).get("Running"):
                    await _call("POST", f"/containers/{other['Id']}/restart", "restart", ok=(404, 409, 500),
                                timeout=120)
        for line in words:
            log(f"  │ {line}")
        if stopped or renamed:
            log(f"↩ The previous {name} is running again")
        if isinstance(e, Crashed):
            raise Crashed(f"the new version did not stay up — {e}") from e
        raise

    sharing = await _sharing(old_id)
    if not one_off:
        # its unnamed volumes stay: the new container uses them now
        await _call("DELETE", f"/containers/{old_id}", "could not remove the old container",
                    ok=(404, 409), params={"force": "true"})
    for other in sharing:
        other_name = other.get("Name", "").lstrip("/")
        log(f"♻ {other_name} shares its network — connecting it to the new container …")
        await recreate(other["Id"], log, ids={**(ids or {}), old_id: new_id})
    return new_id[:12]


# ------------------------------------------------------------- PocketADM itself

def own_id() -> str:
    """The id of the container this process runs in ("" outside Docker)."""
    try:
        with open("/proc/self/mountinfo") as fh:
            # only what is mounted at our own /etc: /host shows other containers' too
            m = re.search(r"/containers/([0-9a-f]{64})/\w[\w.]* /etc/(?:hostname|hosts|resolv\.conf) ", fh.read())
        return m.group(1) if m else ""
    except OSError:
        return ""


async def replace_self(image: str, log: Log) -> None:
    """Update the container this code runs in. It would stop itself halfway, so
    a helper started from the new image does the swap."""
    cid = own_id()
    body = {"Image": image, "Entrypoint": ["python", "-m", "server.recreate"], "Cmd": [cid, image, *(["rslave"] if _shares_mounts() else [])],
            "Labels": {"pocketadm.helper": "self-update"},
            "HostConfig": {"AutoRemove": True, "NetworkMode": "none",
                           "Binds": [f"{dockerapi.SOCKET}:{dockerapi.SOCKET}"]}}
    r = await _call("POST", "/containers/create", "could not prepare PocketADM's own update",
                    params={"name": f"pocketadm-self-update-{secrets.token_hex(3)}"}, json=body)
    await _call("POST", f"/containers/{r.json()['Id']}/start", "could not start PocketADM's own update")
    log("PocketADM restarts on the new version now — the app reconnects in a few seconds. "
        "If the new version does not come up, this one returns.")


def _shares_mounts() -> bool:
    """Whether the server passes on drives that are plugged in later (every
    systemd one does)."""
    try:
        with open("/host/proc/1/mountinfo") as fh:
            return any(f[4] == "/" and any(x.startswith("shared:") for x in f[6:]) for f in map(str.split, fh))
    except OSError:
        return False


async def _main(cid: str, image: str, propagation: str = "") -> None:
    await asyncio.sleep(3)              # let the answer about this job reach the phone
    await recreate(cid, print, image=image, propagation=propagation)


if __name__ == "__main__":
    asyncio.run(_main(*sys.argv[1:4]))
