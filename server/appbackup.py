"""Backups of the apps on this server, and the way back.

One backup is a folder on a drive the user picked, readable without PocketADM:

    <drive>/PocketADM backups/<app>/<2026-12-30 03-00-12>/
        manifest.json       what it is, and a checksum of every archive
        data-0.tar.gz       one archive for each volume or folder of the app
        setup/              its compose file and its containers' settings

An app stands still while its data is copied: a database that writes during the
copy leaves a copy that does not open. It runs again right after that; then the
archives are read back, and only a backup that passed gets its final name.
Which containers are standing still is noted on disk, so a power cut in the
middle does not leave them stopped.

Docker does the copying (its archive interface on a container that never runs),
because only Docker reaches every volume on every kind of install.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import tarfile
import time
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import httpx

from . import appstore, audit, config, dockerapi, files, hostrun, jobs, push, recreate, servicegroups, store, tasks, watch

Log = Callable[[str], None]
FOLDER = "PocketADM backups"
KIND = "pocketadm-app-backup"
STATE = config.DATA_DIR / "app-backups.json"
STANDING = config.DATA_DIR / "app-backups-standing.json"    # containers stopped for a copy right now
BIG = 20 * 10 ** 9              # a folder this size is only included when asked for
SAFETY_DAYS = 14                # how long the copy made before a restore stays
DEFAULTS = {"target": "", "mount": "", "every": "daily", "at": "03:00", "keep": 7,
            "on": [], "off": [], "take": [], "skip": []}
# parts of the server itself, not data of an app
_SYSTEM = re.compile(r"^/(proc|sys|dev|run|var/run|var/lib/docker|boot|lib|lib64|usr|bin|sbin|etc/(localtime|timezone|"
                     r"hosts|hostname|resolv\.conf|passwd|group|ssl|pki|machine-id|os-release|letsencrypt/live))(/|$)|^/$")
_lock = asyncio.Lock()


class NotConnected(ValueError):
    """The drive for the backups is not there."""


# --------------------------------------------------------------- settings

def settings() -> dict:
    return {**DEFAULTS, **(config.settings.get("app_backup") or {})}


def update_settings(changes: dict) -> dict:
    s = settings()
    if "target" in changes:
        folder = files.resolve(str(changes["target"] or ""))
        if not os.path.isdir(folder):
            raise ValueError("This folder does not exist")
        files.check_writable(folder)
        s["target"], s["mount"] = files.display(folder), _mount_of(files.display(folder))
    if "every" in changes:
        if changes["every"] not in ("daily", "weekly", "off"):
            raise ValueError("every: daily, weekly or off")
        s["every"] = changes["every"]
    if "at" in changes:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(changes["at"])):
            raise ValueError("at: a time like 03:00")
        s["at"] = changes["at"]
    if "keep" in changes:
        s["keep"] = max(1, min(60, int(changes["keep"])))
    config.settings["app_backup"] = s
    config.save_settings(config.settings)
    if {"target", "every", "at"} & set(changes):    # the next one is the next moment, not a missed one
        _note(slot=time.time(), problem="")
    return s


def choose(app: str, on: bool | None = None, source: str = "", take: bool | None = None) -> None:
    """Whether an app, or one of its folders, belongs in the backups."""
    s = settings()
    for key, value, yes, no in ((app, on, "on", "off"), (source and f"{app}|{source}", take, "take", "skip")):
        if value is None or not key:
            continue
        s[yes] = [k for k in s[yes] if k != key] + ([key] if value else [])
        s[no] = [k for k in s[no] if k != key] + ([] if value else [key])
    config.settings["app_backup"] = s
    config.save_settings(config.settings)


def _state() -> dict:
    return store.read_json(STATE, {})


def _note(app: str = "", **changes) -> None:
    state = _state()
    (state.setdefault("apps", {}).setdefault(app, {}) if app else state).update(changes)
    store.write_json(STATE, state)


def _mount_of(shown: str) -> str:
    """The drive a folder is on, as the place it is mounted at."""
    drives = files.storage()
    hidden = next((d for d in drives["unseen"] if (shown + "/").startswith(d["mount"] + "/")), None)
    if hidden:
        raise NotConnected("This drive was connected after PocketADM started. Restart PocketADM once, then it can use it.")
    mounts = [d["mount"] for d in drives["filesystems"]]
    return max((m for m in mounts if shown == m or shown.startswith(m.rstrip("/") + "/")), key=len, default="/")


def _root(s: dict) -> Path:
    """The folder the backups are in. When its drive is unplugged, the empty
    folder it is usually mounted at still exists, on the system disk."""
    if not s["target"]:
        raise ValueError("Choose where the backups should go first")
    try:
        folder = files.resolve(s["target"])
        os.listdir(folder)                          # wakes a drive that is mounted on access
    except OSError as e:
        raise NotConnected("The drive for the backups is not connected") from e
    if _mount_of(s["target"]) != s["mount"]:
        raise NotConnected("The drive for the backups is not connected")
    files.check_writable(folder)
    return Path(folder) / FOLDER


# ------------------------------------------------------- what there is to save

_sizes: dict[str, tuple[float, int, bool]] = {}     # source -> (when, bytes, at least)
_measuring: asyncio.Task | None = None


def _holds_backups(path: str, target: str) -> bool:
    """Are the backups inside this folder of the server? Copying it would copy
    every earlier backup into each new one, and a restore would clear them."""
    if not path or not target:
        return False
    place = files.real(files.HOST + target.rstrip("/") + "/" + FOLDER)
    return files.within(place, [files.real(files.HOST + path)])


def _sources(raw: list[dict], app: str, s: dict) -> list[dict]:
    """The volumes and folders the app's containers keep their data in."""
    out: dict[str, dict] = {}
    for c in raw:
        for m in c.get("Mounts") or []:
            kind = m.get("Type")
            if kind == "volume" and m.get("Name"):
                src = {"key": f"volume:{m['Name']}", "type": "volume", "name": m["Name"]}
            elif kind == "bind" and not _SYSTEM.match(m.get("Source", "/")) and not m["Source"].endswith(".sock"):
                src = {"key": f"folder:{m['Source']}", "type": "folder", "name": m["Source"]}
            else:
                continue
            known = out.setdefault(src["key"], {**src, "at": m.get("Destination", ""), "writes": False,
                                                "holds": _holds_backups(m.get("Source", ""), s["target"])})
            known["writes"] = known["writes"] or bool(m.get("RW"))
    # a folder inside another one of the same app is already in that copy
    folders = [x["name"] for x in out.values() if x["type"] == "folder"]
    kept = [x for x in out.values() if x["type"] == "volume"
            or not any(x["name"].startswith(f.rstrip("/") + "/") for f in folders)]
    for x in kept:
        _, x["size"], x["more"] = _sizes.get(x["key"], (0, None, False))
        big = (x["size"] or 0) > BIG
        x["note"] = "the backups themselves are in it" if x["holds"] else "" if x["writes"] and not big else \
            "very big" if x["writes"] else "the app only reads it"
        key = f"{app}|{x['key']}"
        x["on"] = not x["holds"] and (key in s["take"] or (key not in s["skip"] and not x["note"]))
    return sorted(kept, key=lambda x: (not x["on"], x["name"]))


async def _raw() -> list[dict]:
    return [c for c in await dockerapi.containers_raw() if not (c.get("Labels") or {}).get("pocketadm.helper")]


async def apps() -> list[dict]:
    """Every app with data, and whether it is backed up."""
    s, saved = settings(), _state().get("apps", {})
    containers = [c for c in await dockerapi.list_containers() if not c.get("helper")]
    await servicegroups.resolve_images(containers)
    raw = {c["Id"][:12]: c for c in await _raw()}
    own = recreate.own_id()[:12]
    out = []
    for g in servicegroups.annotate(containers):
        ids = [c["id"] for c in g["containers"]]
        if own in ids or g["id"] in ("pocketadm", "helmsman"):
            continue                                # has its own export, and cannot stop itself
        sources = _sources([raw[i] for i in ids if i in raw], g["id"], s)
        if not sources:
            continue
        chosen = [x for x in sources if x["on"]]
        out.append({
            "id": g["id"], "name": g["name"], "icon": g.get("icon", ""), "category": g.get("category", ""),
            "icon_names": g.get("icon_names", []), "containers": g["containers"], "sources": sources,
            "on": g["id"] in s["on"] or (g["id"] not in s["off"] and bool(chosen)),
            "size": sum(x["size"] or 0 for x in chosen),
            **{k: saved.get(g["id"], {}).get(k) for k in ("last_ok", "error")}})
    return sorted(out, key=lambda a: a["name"].lower())


def _folder_size(path: str, budget: float = 6.0) -> tuple[int, bool]:
    """Bytes in a folder; the second value says "at least" when time ran out."""
    real, end, total = (files.HOST + path), time.monotonic() + budget, 0
    if os.path.isfile(real):
        return os.path.getsize(real), False
    stack = [real]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_blocks * 512
                    except OSError:
                        continue
        except OSError:
            continue
        if time.monotonic() > end:
            return total, True
    return total, False


async def _measure() -> None:
    now = time.time()
    found = [x for a in await apps() for x in a["sources"]]
    if any(x["type"] == "volume" for x in found):
        r = await dockerapi.client().get("/system/df", params={"type": "volume"}, timeout=120)
        for v in (r.json().get("Volumes") or []) if r.status_code == 200 else []:
            size = (v.get("UsageData") or {}).get("Size", -1)
            if size >= 0:
                _sizes[f"volume:{v['Name']}"] = (now, size, False)
    for x in found:
        if x["type"] == "folder" and now - _sizes.get(x["key"], (0, 0, 0))[0] > 3600:
            _sizes[x["key"]] = (now, *await asyncio.to_thread(_folder_size, x["name"]))


def measure(found: list[dict]) -> bool:
    """Look up missing or old sizes in the background. True while at it."""
    global _measuring
    if _measuring and not _measuring.done():
        return True
    if all(time.time() - _sizes.get(x["key"], (0, 0, 0))[0] < 3600 for a in found for x in a["sources"]):
        return False
    _measuring = tasks.spawn(_measure(), "measuring apps")
    return True


# ------------------------------------------------------------- the containers

async def _call(method: str, path: str, what: str, ok: tuple[int, ...] = (), **kwargs) -> httpx.Response:
    return await recreate._call(method, path, what, ok, **kwargs)


async def _helper(sources: list[dict], script: str = "") -> str:
    """A container that has the app's data at /data/<n>. It is only there to be
    copied from or to; `script` is for emptying the folders before a restore."""
    own = recreate.own_id()
    image = (await dockerapi.inspect_container(own)).get("Image") if own else ""
    binds = []
    for n, x in enumerate(sources):
        path = os.path.dirname(x["name"]) if x.get("file") and script else x["name"]
        binds.append(f"{path}:/data/{n}" + ("" if script else ":ro"))
    r = await _call("POST", "/containers/create", "Could not get to the app's data",
                    params={"name": f"pocketadm-backup-{secrets.token_hex(4)}"},
                    json={"Image": image or hostrun.HELPER_IMAGE, "User": "0", "Entrypoint": ["sh", "-c", script or "true"],
                          "Cmd": [], "Labels": {"pocketadm.helper": "backup"},
                          "HostConfig": {"Binds": binds, "NetworkMode": "none"}})
    return r.json()["Id"]


async def _discard(cid: str) -> None:
    await dockerapi.client().delete(f"/containers/{cid}", params={"force": "true"})


def _guests(raw: list[dict]) -> dict[str, set[str]]:
    """Containers whose network others use (a VPN's, mostly) -> those others.
    They lose the network for good when it restarts without them."""
    out: dict[str, set[str]] = {}
    for c in raw:
        mode = (c.get("HostConfig") or {}).get("NetworkMode", "")
        if mode.startswith("container:") and c.get("State") == "running":
            out.setdefault(mode[10:22], set()).add(c["Id"][:12])
    return out


def _needed_by_others(members: list[dict], raw: list[dict]) -> bool:
    """A reverse proxy, or a VPN other apps go through: stopping it cuts them
    off (and maybe this page)."""
    ids, guests = {c["id"] for c in members}, _guests(raw)
    return any(p["public"] in (80, 443) for c in members for p in c.get("ports") or []) \
        or any(guests.get(i, set()) - ids for i in ids)


def _size(n: float) -> str:
    unit = next(u for u in ("GB", "MB", "KB") if n >= {"GB": 1e9, "MB": 1e6, "KB": 0}[u])
    return f"{n / {'GB': 1e9, 'MB': 1e6, 'KB': 1e3}[unit]:.{0 if unit != 'GB' else 1}f} {unit}"


def _named(x: dict) -> str:
    """A volume Docker made up a name for is known by where the app has it."""
    return x["at"] if re.fullmatch(r"[0-9a-f]{64}", x["name"]) else x["name"]


async def _stop(members: list[dict], raw: list[dict], log: Log) -> list[str]:
    """Stop the app, databases last, and after them what lends its network.
    Returns what was running; it starts again in the opposite order."""
    running, guests = [c for c in members if c["state"] == "running"], _guests(raw)
    running.sort(key=lambda c: (c["id"] in guests, servicegroups.is_support(c)))
    names = [c["name"] for c in running]
    if names:
        store.write_json(STANDING, {"names": names[::-1], "time": time.time()})
        log("Stopping the app …" if len(names) == 1 else f"Stopping the app's {len(names)} containers …")
    try:
        for name in names:
            dockerapi.hush(name, 1800)
            await _call("POST", f"/containers/{name}/stop", f"{name} did not stop", ok=(304,), params={"t": 60}, timeout=90)
    except Exception:
        await _start(names, log)
        raise
    return names


async def _start(names: list[str], log: Log) -> None:
    failed = []
    for name in names[::-1]:
        try:
            await _call("POST", f"/containers/{name}/start", name, ok=(304,), timeout=90)
        except Exception as e:  # noqa: BLE001 — the others still have to start
            failed.append(str(e))
        dockerapi.hush(name, 5)
    STANDING.unlink(missing_ok=True)
    if failed:
        raise RuntimeError("The app did not start again: " + "; ".join(failed))
    if names:
        log("The app is running again")


async def recover() -> None:
    """PocketADM went down in the middle of a copy: start what was stopped for
    it, and take the helper of that copy away."""
    if config.DEMO or not await dockerapi.available():
        return
    for c in await dockerapi.containers_raw():
        if (c.get("Labels") or {}).get("pocketadm.helper") == "backup":
            await _discard(c["Id"])
    standing = store.read_json(STANDING, None)
    if not standing:
        return
    try:
        await _start(standing["names"][::-1], lambda line: None)
        audit.record("app_backup", target=", ".join(standing["names"])[:120], source="scheduler", status="error",
                     detail="A backup was interrupted. The app was started again.")
    except RuntimeError as e:
        audit.record("app_backup", source="scheduler", status="error", detail=str(e))


# ------------------------------------------------------------------ copying

class _Archive:
    """A .tar.gz being written, with its checksum."""

    def __init__(self, path: Path):
        self.fh = open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
        self.hash, self.zip = hashlib.sha256(), zlib.compressobj(1, wbits=31)
        self.raw = self.size = 0

    def _put(self, data: bytes) -> None:
        self.hash.update(data)
        self.size += len(data)
        self.fh.write(data)

    def add(self, chunk: bytes) -> None:
        self.raw += len(chunk)
        self._put(self.zip.compress(chunk))

    def close(self) -> dict:
        self._put(self.zip.flush())
        self.fh.flush()
        os.fsync(self.fh.fileno())
        self.fh.close()
        return {"bytes": self.size, "raw": self.raw, "sha256": self.hash.hexdigest()}


async def _copy(cid: str, n: int, path: Path, log: Log) -> dict:
    head = await _call("HEAD", f"/containers/{cid}/archive", "The data cannot be read", params={"path": f"/data/{n}"})
    stat = json.loads(base64.b64decode(head.headers["X-Docker-Container-Path-Stat"]))
    is_dir = bool(stat["mode"] >> 31 & 1)
    out, told = _Archive(path), time.monotonic()
    try:
        async with dockerapi.client().stream("GET", f"/containers/{cid}/archive", timeout=httpx.Timeout(60, read=900),
                                             params={"path": f"/data/{n}/." if is_dir else f"/data/{n}"}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"The data cannot be read: {(await r.aread()).decode('utf-8', 'replace')[:300]}")
            async for chunk in r.aiter_bytes(1 << 20):
                await asyncio.to_thread(out.add, chunk)
                if time.monotonic() - told > 3:
                    told = time.monotonic()
                    log(f"⏳ {_size(out.raw)} copied")
        return {**await asyncio.to_thread(out.close), "file": not is_dir}
    finally:
        out.fh.close()


def _check(path: Path, entry: dict) -> None:
    """Read an archive back from the drive: complete, and byte for byte what
    was written."""
    digest, unzip, raw = hashlib.sha256(), zlib.decompressobj(wbits=31), 0
    try:
        with open(path, "rb") as fh:
            while chunk := fh.read(1 << 20):
                digest.update(chunk)
                raw += len(unzip.decompress(chunk))
        good = digest.hexdigest() == entry["sha256"] and raw == entry["raw"] and unzip.eof
    except (OSError, zlib.error):
        good = False
    if not good:
        raise RuntimeError(f"The copy on the drive is damaged ({path.name}). The drive may be failing.")


def _folder_name(app: str, name: str) -> str:
    """One folder per app, also when two have the same name."""
    def clean(text: str) -> str:
        return re.sub(r"[^\w .+-]+", "-", text).strip(" .-")[:60] or "app"
    return clean(name) if clean(name).lower() == clean(app).lower() else f"{clean(name)} ({clean(app)})"


def _setup_files(app: dict, raw: list[dict]) -> dict[str, bytes]:
    """What describes the app, so it can be set up again on another server."""
    out = {}
    project = next((c["compose_project"] for c in app["containers"] if c["compose_project"]), "")
    if project.startswith("helmsman-") and appstore.is_installed(project.removeprefix("helmsman-")):
        folder = appstore.APPS_DIR / project.removeprefix("helmsman-")
        paths = [folder / "docker-compose.yml", folder / "values.json"]
    else:
        labels = next(((c.get("Labels") or {}) for c in raw if (c.get("Labels") or {}).get("com.docker.compose.project")), {})
        paths = [Path(files.HOST + p) for p in labels.get("com.docker.compose.project.config_files", "").split(",") if p]
        if paths:
            paths.append(Path(files.HOST + labels.get("com.docker.compose.project.working_dir", "")) / ".env")
    for p in paths:
        try:
            if p.stat().st_size < 1 << 20:
                out[p.name] = p.read_bytes()
        except OSError:
            continue
    return out


async def back_up(app: dict, log: Log, reason: str = "", only: list[str] | None = None) -> dict:
    """Make one backup of an app. `only`: these sources instead of the chosen ones."""
    s = settings()
    root = await asyncio.to_thread(_root, s)        # a sleeping drive takes seconds to answer
    sources = [dict(x) for x in app["sources"] if (x["key"] in only and not x["holds"] if only is not None else x["on"])]
    if not sources:
        raise ValueError(f"Nothing of {app['name']} is selected for the backup")
    need, st = sum(x["size"] or 0 for x in sources), os.statvfs(root.parent)
    if need > st.f_bavail * st.f_frsize:
        raise RuntimeError(f"Not enough space on the drive: {app['name']} has {_size(need)}, "
                           f"{_size(st.f_bavail * st.f_frsize)} are free. Delete an older backup, or keep fewer.")
    ids = {c["id"] for c in app["containers"]}
    everything = await _raw()
    raw = [c for c in everything if c["Id"][:12] in ids]
    stamp = watch.local_now(watch.settings()).strftime("%Y-%m-%d %H-%M-%S")
    home = root / _folder_name(app["id"], app["name"])
    final, work = home / stamp, home / f"{stamp}.unfinished"
    if not root.exists():
        root.mkdir(mode=0o700)          # databases and passwords of every app
    (work / "setup").mkdir(parents=True)
    manifest = {"kind": KIND, "version": 1, "app": app["id"], "name": app["name"], "icon": app["icon"],
                "category": app["category"], "time": time.time(), "reason": reason, "finished": False, "sources": [],
                "containers": [{"name": c["name"], "image": c["image"], "project": c["compose_project"]} for c in app["containers"]]}
    store.write_json(work / "manifest.json", manifest)
    try:
        for name, data in _setup_files(app, raw).items():
            store.write_atomic(work / "setup" / name, data)
        store.write_json(work / "setup" / "containers.json",
                         [await dockerapi.inspect_container(c["Id"]) for c in raw], indent=1)
        labels = {}
        for x in sources:
            if x["type"] == "volume":
                v = await _call("GET", f"/volumes/{x['name']}", "The volume is gone")
                labels[x["key"]] = {"labels": v.json().get("Labels") or {}, "driver": v.json().get("Driver", "local"),
                                    "options": v.json().get("Options") or {}}
        stopped = []
        needed = _needed_by_others(app["containers"], everything)
        if needed:
            log(f"{app['name']} keeps running during the copy: other apps are connected through it")
        try:
            if not needed:
                stopped = await _stop(app["containers"], everything, log)
            helper = await _helper(sources)
            try:
                for n, x in enumerate(sources):
                    log(f"Copying {_named(x)} …")
                    entry = await _copy(helper, n, work / f"data-{n}.tar.gz", log)
                    manifest["sources"].append({k: x[k] for k in ("key", "type", "name", "at")} |
                                               {"archive": f"data-{n}.tar.gz", **entry, **labels.get(x["key"], {})})
            finally:
                await _discard(helper)
        finally:
            await _start(stopped, log)
        log("Reading the copy back …")
        for entry in manifest["sources"]:
            await asyncio.to_thread(_check, work / entry["archive"], entry)
        manifest.update(finished=True, size=sum(e["bytes"] for e in manifest["sources"]))
        store.write_json(work / "manifest.json", manifest)
        work.rename(final)
    except BaseException as e:
        await asyncio.to_thread(shutil.rmtree, work, ignore_errors=True)
        if isinstance(e, OSError) and e.errno == 28:
            raise RuntimeError("The backup drive is full") from e
        raise
    log(f"✓ {app['name']}: {_size(manifest['size'])}, checked")
    return manifest


# -------------------------------------------------------------- the backups

def _manifest(folder: Path) -> dict | None:
    m = store.read_json(folder / "manifest.json", None)
    return m if isinstance(m, dict) and m.get("kind") == KIND else None


def _id(folder: Path) -> str:
    return f"{folder.parent.name}/{folder.name}"


def listing() -> list[dict]:
    """The backups on the drive, newest first."""
    out = []
    root = _root(settings())
    for folder in root.glob("*/*") if root.is_dir() else ():
        m = _manifest(folder)
        if m and m.get("finished"):
            out.append({"id": _id(folder), **{k: m.get(k) for k in ("app", "name", "icon", "category", "time", "size", "reason")},
                        "sources": [{k: x[k] for k in ("type", "name", "at", "raw")} for x in m["sources"]]})
    return sorted(out, key=lambda b: -b["time"])


def _find(backup_id: str) -> tuple[Path, dict]:
    root = _root(settings())
    folder = root / backup_id
    if not re.fullmatch(r"[^/\\]+/[^/\\]+", backup_id) or ".." in backup_id.split("/") or folder.is_symlink():
        raise ValueError("No such backup")
    m = _manifest(folder)
    if not m or not m.get("finished"):
        raise ValueError("This backup does not exist any more")
    return folder, m


def delete(backup_id: str) -> dict:
    folder, m = _find(backup_id)
    shutil.rmtree(folder)
    _drop_empty(folder.parent)
    return m


def _drop_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass                            # there are others


def _prune(app: str, name: str, keep: int, log: Log) -> None:
    """Remove the oldest backups of an app, and what an interrupted one left."""
    home = _root(settings()) / _folder_name(app, name)
    regular = []
    for folder in home.iterdir():
        m = _manifest(folder)
        if not m or m["app"] != app or folder.is_symlink():
            continue                    # not ours
        old = time.time() - m["time"]
        if m["finished"] and not m["reason"]:
            regular.append((m["time"], folder))
        elif old > (SAFETY_DAYS if m["finished"] else 1) * 86400:
            shutil.rmtree(folder)
    for _, folder in sorted(regular)[:-keep]:
        shutil.rmtree(folder)
        log(f"Removed the backup of {folder.name[:10]}")


# ------------------------------------------------------------- putting it back

async def _fill(folder: Path, sources: list[dict], log: Log) -> None:
    """Replace the content of the app's volumes and folders with an archive's."""
    for x in sources:
        if x["type"] == "volume":       # creating one that exists changes nothing
            await _call("POST", "/volumes/create", "The volume could not be created",
                        json={"Name": x["name"], "Driver": x.get("driver", "local"), "Labels": x.get("labels") or {},
                              "DriverOpts": x.get("options") or {}})
    wipe = " ".join(f"/data/{n}" for n, x in enumerate(sources) if not x["file"])
    helper = await _helper(sources, f"find {wipe} -mindepth 1 -delete" if wipe else "true")
    try:
        await _call("POST", f"/containers/{helper}/start", "The old data could not be cleared")
        r = await _call("POST", f"/containers/{helper}/wait", "The old data could not be cleared", timeout=1800)
        if r.json().get("StatusCode"):
            raise RuntimeError("The old data could not be cleared: " + (await dockerapi.container_logs(helper, 5)).strip()[-300:])
        for n, x in enumerate(sources):
            log(f"Putting back {_named(x)} …")
            archive = folder / x["archive"]
            body = _single(archive, os.path.basename(x["name"])) if x["file"] else _read(archive)
            await _call("PUT", f"/containers/{helper}/archive", f"{x['name']} could not be written",
                        params={"path": f"/data/{n}"}, content=body, timeout=httpx.Timeout(60, read=1800, write=1800))
    finally:
        await _discard(helper)


async def _read(path: Path):
    with open(path, "rb") as fh:
        while chunk := await asyncio.to_thread(fh.read, 1 << 20):
            yield chunk


def _single(path: Path, name: str) -> bytes:
    """An archive of one file, under the name it has on the server."""
    out = io.BytesIO()
    with tarfile.open(path, "r:gz") as src, tarfile.open(fileobj=out, mode="w") as dst:
        member = next(m for m in src if m.isfile())
        content = src.extractfile(member)
        member.name = name
        dst.addfile(member, content)
    return out.getvalue()


async def restore(backup_id: str, log: Log) -> dict:
    """Bring an app back to the state of a backup. Its present state is backed up
    first; if anything goes wrong, that is put back."""
    folder, m = await asyncio.to_thread(_find, backup_id)
    sources = m["sources"]
    for x in sources:
        place = x["name"]
        if x["type"] == "volume":
            r = await dockerapi.client().get(f"/volumes/{x['name']}")
            place = r.json().get("Mountpoint", "") if r.status_code == 200 else ""
        if _holds_backups(place, settings()["target"]):
            raise ValueError(f"The backups themselves are in {_named(x)}, and a restore clears it first. "
                             "Move the backups to another place, then restore.")
    log("Checking the backup …")
    for x in sources:
        await asyncio.to_thread(_check, folder / x["archive"], x)

    keys = {x["key"] for x in sources}
    raw = await _raw()
    raw_ids = {c["Id"][:12] for c in raw
               if any(f"volume:{t.get('Name')}" in keys or f"folder:{t.get('Source')}" in keys for t in c.get("Mounts") or [])}
    now = next((a for a in await apps() if a["id"] == m["app"]), None)
    safety = None
    if now and any(x["key"] in keys for x in now["sources"]):
        log("Saving the present state first …")
        safety = await back_up(now, log, reason="before a restore", only=list(keys))
    ids = raw_ids | {c["id"] for c in (now["containers"] if now else [])}
    guests = _guests(raw)
    ids |= {g for i in ids for g in guests.get(i, ())}
    ids.discard(recreate.own_id()[:12])             # sees the same folder, and has to stay for the rest
    everyone = [c for c in await dockerapi.list_containers() if c["id"] in ids]
    stopped: list[str] = []
    try:
        stopped = await _stop(everyone, raw, log)
        try:
            await _fill(folder, sources, log)
        except Exception as e:
            if not safety:
                raise
            log(f"That did not work ({e}). Putting the present state back …")
            before = next(b for b in await asyncio.to_thread(listing) if b["time"] == safety["time"])
            await _fill((await asyncio.to_thread(_find, before["id"]))[0], safety["sources"], log)
            raise RuntimeError(f"The restore did not work, {m['name']} is as it was before: {e}") from e
    finally:
        await _start(stopped, log)
    if not everyone:
        await _set_up_again(folder, m, log)
    return m


async def _set_up_again(folder: Path, m: dict, log: Log) -> None:
    """The app itself is gone from the server, not only its data."""
    project = next((c["project"] for c in m["containers"] if c["project"].startswith("helmsman-")), "")
    values = store.read_json(folder / "setup" / "values.json", None)
    if project and values is not None and appstore.get_app(project.removeprefix("helmsman-")):
        log(f"Installing {m['name']} again …")
        await appstore.install(project.removeprefix("helmsman-"), {k: v for k, v in values.items() if k != "ACCESS"},
                               values.get("ACCESS", ""), log)
    else:
        log(f"The data is back. {m['name']} itself is not installed any more; how it was set up is in "
            f"{files.display(str(folder / 'setup'))}")


# ---------------------------------------------------------------- when

def _slot(s: dict, now: datetime) -> datetime:
    """The latest moment a backup was due."""
    hour, minute = map(int, s["at"].split(":"))
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if due > now:
        due -= timedelta(days=1)
    if s["every"] == "weekly":                      # in the night to Sunday
        due -= timedelta(days=(due.weekday() + 1) % 7)
    return due


def next_run(s: dict) -> float | None:
    if s["every"] == "off" or not s["target"]:
        return None
    return (_slot(s, watch.local_now(watch.settings())) + timedelta(days=7 if s["every"] == "weekly" else 1)).timestamp()


async def run(only: str = "", log: Log = lambda line: None) -> str:
    """Back up one app, or all that are chosen. Returns what went wrong."""
    async with _lock:
        await _ensure_measured()
        s, failed, done = settings(), [], 0
        chosen = [a for a in await apps() if (a["id"] == only if only else a["on"])]
        if only and not chosen:
            raise ValueError("This app does not exist any more")
        await asyncio.to_thread(_root, s)
        for a in chosen:
            log(f"— {a['name']} —")
            try:
                m = await back_up(a, log)
                _note(a["id"], last_ok=m["time"], error="")
                await asyncio.to_thread(_prune, a["id"], a["name"], s["keep"], log)
                done += 1
            except NotConnected:
                raise
            except Exception as e:  # noqa: BLE001 — the next app is not worse off for it
                log(f"✗ {a['name']}: {e}")
                failed.append(a["name"])
                _note(a["id"], error=str(e)[:300])
        audit.record("app_backup", target=only and chosen[0]["name"], source="ui" if only else "scheduler",
                     status="error" if failed else "ok",
                     detail=f"{done} saved" + (f", not saved: {', '.join(failed)}" if failed else ""))
        return ", ".join(failed)


async def _ensure_measured() -> None:
    """Sizes decide what is too big to be included unasked."""
    if measure(await apps()) and _measuring:
        await asyncio.wait([_measuring], timeout=180)


def start_job(app: dict | None = None) -> jobs.Job:
    title = f"Back up {app['name']}" if app else "Back up all apps"

    async def work(job: jobs.Job) -> None:
        try:
            failed = await run(app["id"] if app else "", job.log)
        except (ValueError, RuntimeError, OSError) as e:
            return job.finish(False, f"✗ {e}")
        job.finish(not failed, f"✗ Not saved: {failed}" if failed else "✓ Everything is saved")
    return jobs.running(title) or jobs.start(title, "app-backup", work)


async def start_restore(backup_id: str) -> jobs.Job:
    _, m = await asyncio.to_thread(_find, backup_id)

    async def work(job: jobs.Job) -> None:
        async with _lock:
            try:
                await restore(backup_id, job.log)
            except (ValueError, RuntimeError, OSError) as e:
                audit.record("app_restore", target=m["name"], status="error", detail=str(e)[:200])
                return job.finish(False, f"✗ {e}")
        audit.record("app_restore", target=m["name"], detail=backup_id)
        job.finish(True, f"✓ {m['name']} is as it was then")
    title = f"Restore {m['name']}"
    return jobs.running(title) or jobs.start(title, "app-restore", work)


async def tick() -> None:
    """Once a minute: is a backup due? An unplugged drive is asked for again
    every hour, and reported once."""
    s, state = settings(), _state()
    if s["every"] == "off" or not s["target"] or _lock.locked():
        return
    due = _slot(s, watch.local_now(watch.settings())).timestamp()
    if state.get("slot", 0) >= due or time.time() < state.get("retry", 0):
        return
    problem = ""
    try:
        failed = await run()
        problem = f"Not saved: {failed}" if failed else ""
        _note(slot=due, problem=problem)
    except (ValueError, OSError, RuntimeError) as e:
        problem = str(e)
        _note(retry=time.time() + 3600, problem=problem)
    if problem and problem != state.get("problem"):
        push.notify("Backup did not work", problem, kind="watch", importance="important", thread="backup",
                    data={"view": "backups"})


def attention() -> list[dict]:
    """What Home should say about the backups."""
    s, state = settings(), _state()
    if not s["target"] or s["every"] == "off" or not state.get("problem"):
        return []
    last = max((a.get("last_ok") or 0 for a in state.get("apps", {}).values()), default=0)
    late = time.time() - last > (15 if s["every"] == "weekly" else 4) * 86400
    return [{"id": f"backup:{state['problem']}", "severity": "warn" if late or "Not saved" in state["problem"] else "info",
             "icon": "archive", "title": "The last backup did not work", "text": state["problem"],
             "action": {"kind": "backups", "target": "", "label": "Look"}}]


def summary() -> dict | None:
    """For the health check: is there a plan, and when did it last work."""
    s = settings()
    if not s["target"] or s["every"] == "off":
        return None
    return {"last_ok": max((a.get("last_ok") or 0 for a in _state().get("apps", {}).values()), default=0),
            "problem": _state().get("problem", "")}


def start() -> None:
    tasks.spawn(recover())
    tasks.every(60, tick, "app backups", first=90)
