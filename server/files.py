"""The file browser: the server's folders, its drives and what fills them —
and managing them: edit, upload, create, rename, move, copy, delete.

The browser shows the host's filesystem through the /host mount, so paths
travel with the /host prefix on the wire and carry a `display` form ("/srv/x")
for people. Browsing is limited to the configured workspaces (by default the
whole host); PocketADM's own credential files stay unreadable here, exactly as
they are for the agent. Changes have their own guardrails (see "managing files").
"""
from __future__ import annotations

import asyncio
import codecs
import errno
import grp
import json
import os
import pwd
import re
import secrets
import shutil
import stat
import time
from collections import deque
from collections.abc import Iterable

from . import ai, config, trash

HOST = "/host" if os.path.isdir("/host") else ""

# file kinds we can safely preview as text
TEXT_EXT = {".txt", ".md", ".markdown", ".log", ".conf", ".cfg", ".ini", ".env",
            ".yml", ".yaml", ".json", ".toml", ".xml", ".html", ".htm", ".css",
            ".js", ".ts", ".jsx", ".tsx", ".py", ".sh", ".bash", ".zsh", ".rb",
            ".go", ".rs", ".c", ".h", ".cpp", ".java", ".php", ".sql", ".csv",
            ".service", ".timer", ".gitignore", ".dockerignore", ".properties", ".swift",
            ".kt", ".lua", ".pl", ".vue", ".svelte", ".scss", ".less", ".nginx", ".rules",
            ".list", ".lock", ".tf", ".hcl", ".mod", ".sum", ".gradle", ".j2", ".tpl"}
TEXT_NAMES = {"Dockerfile", "docker-compose.yml", "Makefile", "LICENSE", "README",
              ".env", ".gitignore", "requirements.txt", "Caddyfile", "Procfile",
              "crontab", "hosts", "fstab", "passwd", "group", "hostname"}
LIST_CAP = 2000


KINDS = {
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff",
              ".svg", ".ico", ".avif"},
    "video": {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".ts"},
    "audio": {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma", ".aiff"},
    "pdf": {".pdf"},
    "archive": {".zip", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".7z", ".rar", ".zst"},
    "document": {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp",
                 ".pages", ".numbers", ".key", ".rtf", ".epub"},
}


def file_kind(name: str) -> str:
    """What a file is, for its icon and how the app opens it."""
    ext = os.path.splitext(name)[1].lower()
    for kind, exts in KINDS.items():
        if ext in exts:
            return kind
    return "text" if looks_text(name) else "file"


def looks_text(name: str) -> bool:
    ext = os.path.splitext(name)[1].lower()
    return ext in TEXT_EXT or name in TEXT_NAMES or ("." not in name and not name.startswith("."))


def display(path: str) -> str:
    """The host's own name for a path seen through the /host mount."""
    if HOST and (path == HOST or path.startswith(HOST + "/")):
        return path[len(HOST):] or "/"
    return path


def real(path: str, last: bool = True) -> str:
    """`path` with its links resolved the way the *server* sees them.

    The host's files sit under /host, so an absolute link in there
    (/etc/localtime → /usr/share/…) means a path under /host as well; the plain
    realpath would follow it into PocketADM's own container. With last=False the
    final part stays as it is: to delete, rename or move a link is about the
    link, never about what it points to."""
    base = os.path.realpath(HOST) if HOST else ""
    prefix = next((b for b in (HOST, base) if b and (path == b or path.startswith(b + "/"))), None)
    if prefix is None:
        name = os.path.basename(path.rstrip("/"))
        if last or name in ("", ".", ".."):
            return os.path.realpath(path)
        return os.path.join(os.path.realpath(os.path.dirname(path.rstrip("/")) or "."), name)
    todo = [p for p in path[len(prefix):].split("/") if p and p != "."]
    done: list[str] = []
    hops = 0
    while todo:
        part = todo.pop(0)
        if part == "..":
            if done:
                done.pop()
            continue
        full = os.path.join(base, *done, part)
        if (todo or last) and os.path.islink(full):
            hops += 1
            if hops > 40:
                raise OSError(errno.ELOOP, "the links on this path go in circles")
            target = os.readlink(full)
            if target.startswith("/"):
                done = []
            todo = [p for p in target.split("/") if p and p != "."] + todo
            continue
        done.append(part)
    return os.path.join(base, *done)


def roots() -> list[str]:
    out: list[str] = []
    # the demo browses only its sample server, not the container around it
    extra = [] if config.DEMO else [ai.DEFAULT_WORKDIR]
    for r in config.get_workspaces() + extra:
        rp = real(r)
        if os.path.isdir(rp) and rp not in out:
            out.append(rp)
    return out


def within(resolved: str, allowed: list[str]) -> bool:
    return any(resolved == r or resolved.startswith(r.rstrip("/") + os.sep) for r in allowed)


def resolve(path: str, last: bool = True) -> str:
    """A requested path, made real and checked against the allowed roots.
    Accepts the host's own form ("/srv/x") as well as the /host form; the
    host's form wins when both exist. last=False: the entry itself, not what a
    link points to (see `real`)."""
    allowed = roots()
    candidates = [path]
    if HOST and path.startswith("/") and not (path == HOST or path.startswith(HOST + "/")):
        candidates.insert(0, HOST + path)
    for candidate in candidates:
        resolved = real(candidate, last)
        if within(resolved, allowed) and os.path.lexists(resolved):
            return resolved
    resolved = real(candidates[-1], last)
    if not within(resolved, allowed):
        raise PermissionError("outside the folders PocketADM may browse")
    return resolved


_owner_cache: dict[tuple[str, int], str] = {}


def _owner(uid: int, kind: str = "user") -> str:
    """User names come from the host's passwd, not the container's."""
    key = (kind, uid)
    if key in _owner_cache:
        return _owner_cache[key]
    name = str(uid)
    path = (HOST or "") + ("/etc/passwd" if kind == "user" else "/etc/group")
    try:
        with open(path) as f:
            for line in f:
                parts = line.split(":")
                if len(parts) > 2 and parts[2] == str(uid):
                    name = parts[0]
                    break
    except OSError:
        try:
            name = pwd.getpwuid(uid).pw_name if kind == "user" else grp.getgrgid(uid).gr_name
        except (KeyError, OSError):
            pass
    _owner_cache[key] = name
    return name


def listing(path: str, files: bool = True, hidden: bool = False) -> dict:
    allowed = roots()
    if not path:
        return {"path": "", "display": "", "parent": "", "dirs": [
                    {"name": display(r), "path": r, "display": display(r)} for r in allowed],
                "file_entries": [], "files": 0, "roots": allowed, "hidden": 0,
                "truncated": False}
    resolved = resolve(path)
    if not os.path.isdir(resolved):
        raise FileNotFoundError("not a directory")
    dirs, entries, file_count, hidden_count = [], [], 0, 0
    mounts = mount_points()
    with os.scandir(resolved) as it:
        items = sorted(it, key=lambda e: e.name.lower())
    for e in items:
        if e.name.startswith("."):
            hidden_count += 1
            if not hidden:
                continue
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        is_link = stat.S_ISLNK(st.st_mode)
        try:
            is_dir = e.is_dir(follow_symlinks=True)
        except OSError:
            is_dir = False
        info = {"name": e.name, "path": os.path.join(resolved, e.name),
                "display": display(os.path.join(resolved, e.name)),
                "modified": st.st_mtime, "mode": stat.filemode(st.st_mode),
                "owner": _owner(st.st_uid), "link": is_link}
        if is_dir:
            if len(dirs) < LIST_CAP:
                drive = mounts.get(info["display"])
                if drive:
                    info["drive"] = drive
                dirs.append(info)
        else:
            file_count += 1
            if files and len(entries) < LIST_CAP:
                entries.append({**info, "size": st.st_size, "text": looks_text(e.name),
                                "kind": file_kind(e.name)})
    parent = os.path.dirname(resolved)
    if not within(parent, allowed) or parent == resolved:
        parent = ""
    try:
        here = os.statvfs(resolved)
        free = here.f_bavail * here.f_frsize
    except OSError:
        free = 0
    return {"path": resolved, "display": display(resolved), "parent": parent,
            "dirs": dirs, "file_entries": entries, "files": file_count,
            "hidden": hidden_count, "roots": allowed, "free": free,
            "truncated": len(dirs) >= LIST_CAP or (files and len(entries) >= LIST_CAP)}


READ_CAP = 512 * 1024                 # what a phone shows without asking
EDIT_MAX = 4 * 1024 * 1024


def text_encoding(raw: bytes, partial: bool = False) -> str:
    """The encoding a text file is in: UTF-8, or the one-byte Windows/Latin-1
    set old configuration files still use. Saving uses the same one."""
    try:
        codecs.getincrementaldecoder("utf-8")().decode(raw, final=not partial)
        return "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        raw.decode("cp1252")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"


def read_text(path: str, full: bool = False) -> dict:
    """A text file for the preview or the editor — the first 512 KB, or with
    `full` everything the editor can save (4 MB)."""
    resolved = resolve(path)
    if ai.is_protected_path(resolved):
        raise PermissionError("this file holds PocketADM's own credentials")
    if not os.path.isfile(resolved):
        raise FileNotFoundError("not a file")
    cap = EDIT_MAX if full else READ_CAP
    with open(resolved, "rb") as fh:
        st = os.fstat(fh.fileno())
        raw = fh.read(cap + 1)
    truncated = len(raw) > cap
    raw = raw[:cap]
    meta = {"path": resolved, "display": display(resolved), "size": st.st_size,
            "modified": st.st_mtime, "mode": stat.filemode(st.st_mode), "owner": _owner(st.st_uid),
            "writable": not any(display(resolved).startswith(p + "/") for p in NO_WRITE),
            "editable_size": st.st_size <= EDIT_MAX}
    if b"\x00" in raw[:4096]:
        return {**meta, "binary": True, "content": "", "truncated": truncated}
    encoding = text_encoding(raw, truncated)
    return {**meta, "binary": False, "truncated": truncated, "encoding": encoding,
            "content": raw.decode(encoding, "ignore" if truncated else "replace")}


def raw_path(path: str) -> str:
    """A file the app may download (QuickLook preview, share sheet)."""
    resolved = resolve(path)
    if ai.is_protected_path(resolved):
        raise PermissionError("this file holds PocketADM's own credentials")
    if not os.path.isfile(resolved):
        raise FileNotFoundError("not a file")
    return resolved


# ------------------------------------------------------------- drives

REAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "exfat", "vfat", "msdos", "ntfs",
           "ntfs3", "fuseblk", "f2fs", "jfs", "reiserfs", "hfsplus", "apfs", "bcachefs",
           "nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "fuse.rclone", "9p",
           "fuse.mergerfs", "fuse.glusterfs", "ceph", "ext4dev"}
NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "fuse.rclone", "9p",
              "fuse.glusterfs", "ceph"}


def parse_mountinfo(text: str) -> list[dict]:
    """Real filesystems from /proc/<pid>/mountinfo, one per device: bind mounts
    and container overlays are views of something already listed."""
    seen: dict[str, dict] = {}
    for line in text.splitlines():
        parts = line.split()
        if " - " not in line or len(parts) < 10:
            continue
        left, right = line.split(" - ", 1)
        lp, rp = left.split(), right.split()
        if len(lp) < 5 or len(rp) < 2:
            continue
        dev, root, mount = lp[2], lp[3], lp[4].replace("\\040", " ")
        fstype, source = rp[0], rp[1]
        if fstype not in REAL_FS:
            continue
        if mount.startswith(("/snap/", "/var/lib/docker/", "/proc", "/sys", "/dev")) or \
                (mount.startswith("/run/") and not mount.startswith("/run/media/")):
            continue
        entry = {"mount": mount, "device": source, "fstype": fstype, "dev": dev, "root": root}
        prev = seen.get(dev)
        # keep the mount of the whole filesystem, then the shortest path
        if prev is None or (root == "/" and prev["root"] != "/") or \
                (root == prev["root"] and len(mount) < len(prev["mount"])):
            seen[dev] = entry
    return sorted(seen.values(), key=lambda e: (e["mount"] != "/", e["mount"]))


def _block_name(source: str, host: str) -> str:
    """/dev/sda1 -> sda1, /dev/mapper/vg-lv -> dm-0."""
    if not source.startswith("/dev/"):
        return ""
    real = os.path.realpath(host + source) if host else os.path.realpath(source)
    return os.path.basename(real)


def _disk_of(block: str, host: str) -> str:
    """The physical disk a partition or LVM volume lives on."""
    sys_block = f"{host}/sys/class/block/{block}"
    if not os.path.exists(sys_block):
        return block
    slaves = f"{host}/sys/block/{block}/slaves"
    if os.path.isdir(slaves):
        under = sorted(os.listdir(slaves))
        if under:
            return _disk_of(under[0], host)
    if os.path.exists(f"{host}/sys/block/{block}"):
        return block
    parent = os.path.basename(os.path.dirname(os.path.realpath(sys_block)))
    return parent or block


def _read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _labels(host: str) -> dict[str, str]:
    out = {}
    base = f"{host}/dev/disk/by-label"
    try:
        for name in os.listdir(base):
            target = os.path.basename(os.readlink(os.path.join(base, name)))
            out[target] = name.replace("\\x20", " ")
    except OSError:
        pass
    return out


def storage() -> dict:
    """The server's drives as people think of them: the system disk, data
    disks, and the USB drive plugged in for backups — with how full each is."""
    host = HOST
    info_path = f"{host}/proc/1/mountinfo" if host else "/proc/self/mountinfo"
    text = _read(info_path)
    labels = _labels(host)
    out, unseen = [], []
    reachable = _own_mounts()
    for fs in parse_mountinfo(text):
        path = (host + fs["mount"]) if host and fs["mount"] != "/" else (host or "/")
        if host and path != host and path not in reachable:
            # Plugged in after PocketADM started: what we see at this path is the
            # empty folder below the drive, so its numbers would be another drive's.
            unseen.append({"mount": fs["mount"], "label": labels.get(_block_name(fs["device"], host), "")})
            continue
        try:
            st = os.statvfs(path)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = total - st.f_bfree * st.f_frsize
        if total <= 0:
            continue
        block = _block_name(fs["device"], host)
        disk = _disk_of(block, host) if block else ""
        transport = ""
        if disk:
            link = os.path.realpath(f"{host}/sys/block/{disk}")
            transport = "usb" if "/usb" in link else "nvme" if disk.startswith("nvme") else \
                "sata" if disk.startswith("sd") else ""
        removable = _read(f"{host}/sys/block/{disk}/removable") == "1" if disk else False
        network = fs["fstype"] in NETWORK_FS
        external = transport == "usb" or removable
        kind = "network" if network else "external" if external else \
            "system" if fs["mount"] == "/" else \
            "boot" if fs["mount"].startswith("/boot") else "data"
        out.append({
            "mount": fs["mount"], "path": path, "device": fs["device"], "fstype": fs["fstype"],
            "label": labels.get(block, ""), "model": _read(f"{host}/sys/block/{disk}/device/model") if disk else "",
            "disk": disk, "transport": transport, "removable": removable, "external": external,
            "kind": kind, "total": total, "used": max(0, used), "free": free,
            "percent": round(100.0 * max(0, used) / total, 1) if total else 0.0,
            "browsable": within(os.path.realpath(path), roots()),
        })
    order = {"system": 0, "data": 1, "external": 2, "network": 3, "boot": 4}
    out.sort(key=lambda f: (order.get(f["kind"], 9), f["mount"]))
    return {"filesystems": out, "unseen": unseen}


def _own_mounts() -> set[str]:
    """Where this process has something mounted, as opposed to the server."""
    return {line.split()[4].replace("\\040", " ") for line in _read("/proc/self/mountinfo").splitlines() if line.count(" ") > 5}


_mounts_cache: dict = {"t": 0.0, "value": {}}


def mount_points() -> dict[str, dict]:
    """Folders that are drives of their own ("/mnt/t5" -> an external disk),
    so the browser can mark them. Cached for a minute."""
    if time.time() - _mounts_cache["t"] < 60:
        return _mounts_cache["value"]
    value = {}
    try:
        if config.DEMO:
            from . import demodata
            source = demodata.storage()
        else:
            source = storage()
        for fs in source["filesystems"]:
            if fs["mount"] != "/":
                value[fs["mount"]] = {"kind": fs["kind"], "percent": fs["percent"],
                                      "label": fs["label"] or fs["model"], "free": fs["free"]}
    except Exception:
        pass
    _mounts_cache.update(t=time.time(), value=value)
    return value


# ------------------------------------------------------------- sizes and search

_usage_cache: dict[str, tuple[float, dict]] = {}


async def usage(path: str, timeout: int = 45) -> dict:
    """How much each folder directly inside `path` holds (du, one filesystem),
    biggest first — the answer to "what is filling my disk"."""
    resolved = resolve(path)
    hit = _usage_cache.get(resolved)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    proc = await asyncio.create_subprocess_exec(
        "du", "-b", "--max-depth=1", "--one-file-system", resolved,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    partial = False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        out, _ = await proc.communicate()
        partial = True
    children, total = [], 0
    for line in out.decode("utf-8", "replace").splitlines():
        size, _, name = line.partition("\t")
        if not size.isdigit():
            continue
        if name.rstrip("/") == resolved.rstrip("/"):
            total = int(size)
            continue
        children.append({"name": os.path.basename(name), "path": name,
                         "display": display(name), "bytes": int(size)})
    children.sort(key=lambda c: -c["bytes"])
    result = {"path": resolved, "display": display(resolved), "total": total,
              "children": children[:60], "partial": partial or not total}
    if not partial:
        _usage_cache[resolved] = (time.time(), result)
    return result


def search(path: str, query: str, limit: int = 200, budget: float = 6.0) -> dict:
    """Files and folders under `path` whose name contains `query` — breadth
    first, within a time budget, never following links off the tree."""
    resolved = resolve(path)
    needle = query.strip().lower()
    if len(needle) < 2:
        raise ValueError("search for at least two characters")
    deadline = time.monotonic() + budget
    queue, hits, scanned = deque([resolved]), [], 0
    complete = True
    while queue:
        if time.monotonic() > deadline or len(hits) >= limit:
            complete = False
            break
        current = queue.popleft()
        try:
            with os.scandir(current) as it:
                for e in it:
                    scanned += 1
                    try:
                        is_dir = e.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if needle in e.name.lower():
                        try:
                            size = 0 if is_dir else e.stat(follow_symlinks=False).st_size
                        except OSError:
                            size = 0
                        hits.append({"name": e.name, "path": e.path, "display": display(e.path),
                                     "dir": is_dir, "size": size, "text": looks_text(e.name),
                                     "kind": "folder" if is_dir else file_kind(e.name)})
                        if len(hits) >= limit:
                            break
                    if is_dir and e.name not in ("proc", "sys", "dev") \
                            and not e.name.startswith("overlay"):
                        queue.append(e.path)
        except OSError:
            continue
    return {"path": resolved, "display": display(resolved), "query": query, "hits": hits,
            "scanned": scanned, "complete": complete and len(hits) < limit}


# ------------------------------------------------------------- managing files
#
# Root-on-host either way (the agent can do all of this after a tap), so the
# browser may change files too — with guardrails that make a slip on a phone
# survivable: the system's own folders, mounted drives, Docker's storage and the
# roots themselves cannot be deleted or moved, /proc, /sys and /dev are never
# written, PocketADM's own credentials stay untouchable, every overwrite keeps
# the previous version for an undo, deleting goes through a trash (trash.py),
# and new files belong to whoever owns the folder they land in.

BACKUP_DIR = config.DATA_DIR / "file_versions"
BACKUP_KEEP = 60
BACKUP_MAX = 8 * 1024 * 1024          # bigger files are not versioned
SYSTEM_DIRS = {"/", "/bin", "/boot", "/boot/efi", "/boot/grub", "/dev", "/etc", "/etc/docker",
               "/etc/pam.d", "/etc/ssh", "/etc/systemd", "/etc/systemd/system", "/home", "/lib",
               "/lib32", "/lib64", "/libx32", "/lost+found", "/media", "/mnt", "/opt", "/proc",
               "/root", "/root/.ssh", "/run", "/sbin", "/snap", "/srv", "/sys", "/tmp", "/usr",
               "/usr/bin", "/usr/lib", "/usr/lib64", "/usr/local", "/usr/sbin", "/usr/share",
               "/var", "/var/lib", "/var/lib/containerd", "/var/lib/docker", "/var/lib/dpkg",
               "/var/lib/systemd", "/var/log"}
SYSTEM_FILES = {"/etc/passwd", "/etc/shadow", "/etc/group", "/etc/gshadow", "/etc/sudoers",
                "/etc/fstab", "/etc/ssh/sshd_config"}
NO_WRITE = ("/proc", "/sys", "/dev")
# Docker's own bookkeeping; what an app keeps in a volume is the user's
DOCKER_DIRS = ("/var/lib/docker", "/var/lib/containerd")
VOLUME_CONTENT = re.compile(r"^/var/lib/docker/volumes/[^/]+/_data/.")


class Conflict(Exception):
    """The file changed on the server since it was opened."""


def _mountinfo(path: str) -> list[tuple[str, str, str]]:
    """(device, path inside the filesystem, mount point) per mount."""
    out = []
    for line in _read(path).splitlines():
        f = line.split()
        if len(f) > 4:
            out.append((f[2], f[3].replace("\\040", " "), f[4].replace("\\040", " ")))
    return out


def _mounted_below(shown: str) -> str:
    """A mount point at or inside a path of the server ("" if there is none)."""
    if HOST:
        points = {m for _, _, m in _mountinfo(f"{HOST}/proc/1/mountinfo")}
        points |= {display(m) for m in trash.container_mounts() if m.startswith(HOST + "/")}
    else:
        points = set(trash.container_mounts())
    inside = shown.rstrip("/") + "/"
    return next((p for p in sorted(points) if p == shown or p.startswith(inside)), "")


_own_data: list[str] | None = None


def _own_data_on_host() -> list[str]:
    """Where PocketADM's own state lies on the server, seen from the server."""
    global _own_data
    if _own_data is None:
        found = [str(config.DATA_DIR)] if not HOST else []
        own = next(((dev, root) for dev, root, m in _mountinfo("/proc/self/mountinfo")
                    if m == str(config.DATA_DIR)), None)
        if HOST and own:
            dev, inside = own
            for d, root, m in _mountinfo(f"{HOST}/proc/1/mountinfo"):
                if d == dev and (root == "/" or inside == root or inside.startswith(root + "/")):
                    rest = inside if root == "/" else inside[len(root):]
                    found.append(m.rstrip("/") + rest)
        _own_data = found
    return _own_data


def check_writable(resolved: str, removing: bool = False) -> None:
    """Raises PermissionError for what a file manager must not touch."""
    shown = display(resolved)
    if any(shown == p or shown.startswith(p + "/") for p in NO_WRITE):
        raise PermissionError(f"{shown} is part of the running system and cannot be changed here")
    if ai.is_protected_path(resolved):
        raise PermissionError("this file holds PocketADM's own credentials")
    if not removing:
        return
    if shown in SYSTEM_DIRS or resolved in roots():
        raise PermissionError(f"{shown} is a system folder — it cannot be deleted or moved")
    if shown in SYSTEM_FILES:
        raise PermissionError(f"the server does not work without {shown} — it cannot be deleted or moved")
    if shown.startswith("/home/") and shown.count("/") == 2:
        raise PermissionError(f"{shown} is a user's home folder — it cannot be deleted or moved")
    if any(shown.startswith(d + "/") for d in DOCKER_DIRS) and not VOLUME_CONTENT.match(shown):
        raise PermissionError(f"{shown} is managed by Docker — remove the app or volume itself instead")
    if any(own == shown or own.startswith(shown + "/") for own in _own_data_on_host()):
        raise PermissionError(f"{shown} holds PocketADM's own data — it cannot be deleted or moved")
    if os.path.isdir(resolved) and not os.path.islink(resolved):
        mount = _mounted_below(shown)
        if mount:
            raise PermissionError(f"a drive is mounted at {mount} — unmount it first")


def _safe_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\x00" in name \
            or len(os.fsencode(name)) > 255:
        raise ValueError("not a valid name")
    return name


def _inherit_owner(path: str, parent: str) -> None:
    """A new file or folder belongs to whoever owns the folder it is in."""
    try:
        st = os.stat(parent)
        os.chown(path, st.st_uid, st.st_gid, follow_symlinks=False)
    except OSError:
        pass


def _need_space(folder: str, size: int) -> None:
    """Refuse up front what the drive cannot hold (and leave it some room)."""
    try:
        st = os.statvfs(folder)
    except OSError:
        return
    if st.f_blocks and size + 1024 * 1024 > st.f_bavail * st.f_frsize:
        raise OSError(errno.ENOSPC, "not enough free space on this drive")


def _keep_version(resolved: str) -> str:
    """A copy of the file as it was, for an undo. Returns its id ("" if none)."""
    try:
        if not os.path.isfile(resolved) or os.path.getsize(resolved) > BACKUP_MAX:
            return ""
        BACKUP_DIR.mkdir(exist_ok=True)
        os.chmod(BACKUP_DIR, 0o700)
        vid = f"{int(time.time())}-{secrets.token_hex(4)}"
        shutil.copy2(resolved, BACKUP_DIR / vid)
        (BACKUP_DIR / f"{vid}.json").write_text(json.dumps({"path": resolved, "t": time.time()}))
        versions = sorted(p for p in BACKUP_DIR.iterdir() if not p.name.endswith(".json"))
        for old in versions[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
            (BACKUP_DIR / f"{old.name}.json").unlink(missing_ok=True)
        return vid
    except OSError:
        return ""


def _stat_info(resolved: str) -> dict:
    st = os.stat(resolved, follow_symlinks=os.path.exists(resolved))
    return {"path": resolved, "display": display(resolved), "size": st.st_size,
            "modified": st.st_mtime, "mode": stat.filemode(st.st_mode), "owner": _owner(st.st_uid)}


def _write_all(fd: int, data: bytes) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]
    os.ftruncate(fd, len(data))
    os.fsync(fd)


def _overwrite(path: str, data: bytes) -> None:
    """Replace a file's content, keeping the file: a container that mounts just
    this file, a second hard link and its ACLs all keep pointing at it — a
    renamed copy would leave them with the old text. If the write fails, the
    previous content goes back."""
    folder = os.path.dirname(path)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
    except OSError as e:
        if e.errno != errno.ETXTBSY:
            raise
        _replace(path, data, os.stat(path))       # a program that is running
        return
    try:
        with os.fdopen(os.dup(fd), "rb") as fh:
            before = fh.read()
        _need_space(folder, max(0, len(data) - len(before)))
        try:
            _write_all(fd, data)
        except OSError:
            _write_all(fd, before)
            raise
    finally:
        os.close(fd)


def _replace(path: str, data: bytes, like: os.stat_result | None) -> None:
    """Write a new file and rename it into place."""
    folder = os.path.dirname(path)
    tmp = os.path.join(folder, f".pocketadm-{secrets.token_hex(6)}")
    try:
        with open(tmp, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _take_over(tmp, folder, like)
        os.replace(tmp, path)
    except BaseException:
        _unlink_quietly(tmp)
        raise


def _take_over(tmp: str, folder: str, like: os.stat_result | None) -> None:
    """Owner and mode of a file about to take its place."""
    if like is None:
        os.chmod(tmp, 0o644)
        _inherit_owner(tmp, folder)
        return
    try:
        os.chown(tmp, like.st_uid, like.st_gid)
    except OSError:
        pass
    os.chmod(tmp, stat.S_IMODE(like.st_mode))


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _encode_like(before: bytes, content: str) -> bytes:
    """The edited text in the shape the file had: its encoding, its Windows line
    ends and its byte-order mark — text fields on phones and in browsers hand
    all three back as plain "\\n" UTF-8."""
    crlf = before.count(b"\r\n")
    if crlf > before.count(b"\n") - crlf and "\r\n" not in content:
        content = content.replace("\n", "\r\n")
    if before.startswith(codecs.BOM_UTF8) and not content.startswith("\ufeff"):
        content = "\ufeff" + content
    encoding = text_encoding(before)
    try:
        return content.encode(encoding)
    except UnicodeEncodeError as e:
        raise ValueError(f"this file is stored as {encoding}, which has no “{content[e.start]}” — "
                         "convert it to UTF-8 first or leave that character out") from None


def write_text(path: str, content: str, expected_modified: float | None = None,
               create: bool = False, whole: bool = False) -> dict:
    """Save a text file. An existing file keeps its owner, mode and encoding, and
    the previous version is kept for an undo; `expected_modified` refuses to
    overwrite a file that changed on the server since it was opened. `whole`
    says the client had loaded all of a file larger than the preview shows."""
    if len(content.encode("utf-8", "surrogatepass")) > EDIT_MAX:
        raise ValueError("too large to edit here (4 MB at most)")
    if create:
        parent = resolve(os.path.dirname(path.rstrip("/")) or "/")
        resolved = os.path.join(parent, _safe_name(os.path.basename(path.rstrip("/"))))
        if os.path.lexists(resolved):
            raise FileExistsError("a file with this name already exists")
        check_writable(resolved)
        data = content.encode("utf-8")
        _need_space(parent, len(data))
        _replace(resolved, data, None)
        return {**_stat_info(resolved), "version": ""}
    resolved = resolve(path)
    if not os.path.isfile(resolved):
        raise FileNotFoundError("not a file")
    check_writable(resolved)
    st = os.stat(resolved)
    if expected_modified and abs(st.st_mtime - expected_modified) > 0.001:
        raise Conflict("the file changed on the server since you opened it")
    if st.st_size > EDIT_MAX or (st.st_size > READ_CAP and not whole):
        raise ValueError("only the beginning of this file was loaded — saving would cut off the rest")
    with open(resolved, "rb") as fh:
        data = _encode_like(fh.read(), content)
    version = _keep_version(resolved)
    _overwrite(resolved, data)
    return {**_stat_info(resolved), "version": version}


def restore_version(version: str) -> dict:
    """Put back the file as it was before a save (the undo after an edit). What
    it replaces is kept in turn, so an undo can be undone."""
    if not version or "/" in version or version.startswith("."):
        raise ValueError("bad version")
    try:
        meta = json.loads((BACKUP_DIR / f"{version}.json").read_text())
        data = (BACKUP_DIR / version).read_bytes()
    except (OSError, ValueError):
        raise FileNotFoundError("that version is gone")
    target = real(meta["path"])
    if not within(target, roots()):
        raise PermissionError("outside the folders PocketADM may change")
    check_writable(target)
    kept = _keep_version(target)
    if os.path.isfile(target):
        _overwrite(target, data)
    else:
        _replace(target, data, os.stat(BACKUP_DIR / version))
        _inherit_owner(target, os.path.dirname(target))
    return {**_stat_info(target), "version": kept}


def make_dir(parent: str, name: str) -> dict:
    base = resolve(parent)
    if not os.path.isdir(base):
        raise FileNotFoundError("not a folder")
    target = os.path.join(base, _safe_name(name))
    check_writable(target)
    os.mkdir(target, 0o755)
    _inherit_owner(target, base)
    return {"path": target, "display": display(target)}


def _put_aside(target: str) -> str:
    """Whatever is at `target` makes room — into the trash if the drive has one,
    else next to it, to be removed once the replacement is in place."""
    try:
        trash.put(target)
        return ""
    except trash.Unavailable:
        aside = os.path.join(os.path.dirname(target), f".pocketadm-{secrets.token_hex(6)}")
        os.rename(target, aside)
        return aside


def save_upload(parent: str, name: str, chunks: Iterable[bytes], overwrite: bool = False,
                expected: int | None = None) -> dict:
    """Store an uploaded file (an iterable of byte chunks) in a folder. It only
    appears under its name once it is complete; an iterable that raises, or
    fewer bytes than `expected`, leaves everything as it was."""
    base = resolve(parent)
    if not os.path.isdir(base):
        raise FileNotFoundError("not a folder")
    target = os.path.join(base, _safe_name(name))
    check_writable(target)
    if os.path.lexists(target):
        if os.path.isdir(target):
            raise FileExistsError("a folder with this name already exists")
        if not overwrite:
            raise FileExistsError("a file with this name already exists")
    if expected:
        _need_space(base, expected)
    tmp = os.path.join(base, f".pocketadm-{secrets.token_hex(6)}.upload")
    size = 0
    try:
        with open(tmp, "xb") as fh:
            for chunk in chunks:
                fh.write(chunk)
                size += len(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        if expected is not None and size != expected:
            raise ValueError("the upload was interrupted — nothing was changed")
        if os.path.lexists(target):
            _take_over(tmp, base, os.stat(target) if os.path.isfile(target) else None)
            aside = _put_aside(target)
            try:
                os.rename(tmp, target)
            except OSError:
                if aside:
                    os.rename(aside, target)
                raise
            if aside:
                _unlink_quietly(aside)
        else:
            _take_over(tmp, base, None)
            os.rename(tmp, target)
    except BaseException:
        _unlink_quietly(tmp)
        raise
    changed()
    return {**_stat_info(target)}


def rename(path: str, new_name: str) -> dict:
    src = resolve(path, last=False)
    if not os.path.lexists(src):
        raise FileNotFoundError("it is no longer there")
    check_writable(src, removing=True)
    dst = os.path.join(os.path.dirname(src), _safe_name(new_name))
    check_writable(dst)
    # on a drive that ignores case "photo.JPG" → "photo.jpg" is the same file
    if os.path.lexists(dst) and not os.path.samestat(os.lstat(src), os.lstat(dst)):
        raise FileExistsError("something with this name already exists")
    os.rename(src, dst)
    return {"path": dst, "display": display(dst)}


def _copy(src: str, dst: str) -> None:
    """Copy a file, folder or link with modes, times and owners; a copy that
    fails halfway is removed again."""
    try:
        if os.path.isdir(src) and not os.path.islink(src):
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst, follow_symlinks=False)
        pairs = [(src, dst)]
        if os.path.isdir(dst) and not os.path.islink(dst):
            for base, dirs, names in os.walk(dst):
                rel = os.path.relpath(base, dst)
                pairs += [(os.path.normpath(os.path.join(src, rel, n)), os.path.join(base, n))
                          for n in dirs + names]
        for a, b in pairs:
            st = os.lstat(a)
            try:
                os.chown(b, st.st_uid, st.st_gid, follow_symlinks=False)
                if st.st_mode & 0o6000 and not stat.S_ISLNK(st.st_mode):
                    os.chmod(b, stat.S_IMODE(st.st_mode))     # chown drops setuid
            except OSError:
                pass                                          # exFAT & co. have no owners
    except BaseException as e:
        _remove(dst)
        if isinstance(e, shutil.Error) and e.args and e.args[0]:
            raise OSError(errno.EIO, f"copying failed: {e.args[0][0][2]}") from e
        raise


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)


def _tree_size(path: str) -> int:
    if os.path.islink(path) or not os.path.isdir(path):
        return os.lstat(path).st_size
    total = 0
    for base, _, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    return total


def move(paths: list[str], dest: str, copy: bool = False, overwrite: bool = False) -> dict:
    """Move or copy files and folders into another folder. Everything is checked
    before anything happens, so a refusal never leaves half the selection moved."""
    target_dir = resolve(dest)
    if not os.path.isdir(target_dir):
        raise FileNotFoundError("the destination is not a folder")
    plan: list[tuple[str, str]] = []
    for path in paths:
        entry = resolve(path, last=False)
        # copying a link copies what it shows; moving one moves the link
        src = resolve(path) if copy and os.path.exists(real(entry)) else entry
        if not os.path.lexists(src):
            raise FileNotFoundError(f"{os.path.basename(entry)} is no longer there")
        check_writable(src, removing=not copy)
        dst = os.path.join(target_dir, os.path.basename(entry))
        check_writable(dst)
        if dst == src:
            raise ValueError("it is already there")
        if os.path.isdir(src) and not os.path.islink(src) \
                and (target_dir + "/").startswith(src + "/"):
            raise ValueError("a folder cannot go inside itself")
        if any(d == dst for _, d in plan):
            raise ValueError(f"two of these are called {os.path.basename(entry)}")
        if os.path.lexists(dst):
            if not overwrite:
                raise FileExistsError(f"{os.path.basename(entry)} already exists there")
            check_writable(dst, removing=True)
            if (src + "/").startswith(dst + "/"):
                raise ValueError(f"{os.path.basename(entry)} is inside the folder it would replace")
        plan.append((src, dst))
    here = os.stat(target_dir).st_dev
    _need_space(target_dir, sum(_tree_size(s) for s, _ in plan if copy or os.lstat(s).st_dev != here))
    done = []
    for src, dst in plan:
        aside = _put_aside(dst) if os.path.lexists(dst) else None
        try:
            if copy:
                _copy(src, dst)
            else:
                try:
                    os.rename(src, dst)
                except OSError as e:
                    if e.errno != errno.EXDEV:
                        raise
                    _copy(src, dst)               # to another drive
                    _remove(src)
        except BaseException:
            if aside and not os.path.lexists(dst):
                os.rename(aside, dst)
            raise
        if aside:
            _remove(aside)
        done.append(display(dst))
    changed()
    return {"done": done}


def delete(paths: list[str], to_trash: bool = False) -> dict:
    """Delete files and folders — for good, or into the trash of their drive.
    A link is deleted itself; what it points to stays. Raises
    trash.Unavailable when the drive cannot keep a trash."""
    targets = []
    for path in paths:
        target = resolve(path, last=False)
        if not os.path.lexists(target):
            raise FileNotFoundError(f"{os.path.basename(target)} is no longer there")
        check_writable(target, removing=True)
        targets.append(target)
    removed, kept = [], []
    for target in dict.fromkeys(targets):
        if any(target.startswith(other + "/") for other in targets):
            continue                              # goes with its folder
        if to_trash and not trash.holds(target):
            kept.append(trash.put(target)["id"])
        else:
            _remove(target)
        removed.append(display(target))
    changed()
    return {"removed": removed, "trash": kept}


def chmod(path: str, mode: str, recursive: bool = False) -> dict:
    target = resolve(path)
    check_writable(target)
    if not re.fullmatch(r"[0-7]{3,4}", mode or ""):
        raise ValueError("give the mode as three octal digits, e.g. 644")
    value = int(mode, 8)
    if not (recursive and os.path.isdir(target)):
        os.chmod(target, value)
        return _stat_info(target)
    if display(target) in SYSTEM_DIRS:
        raise PermissionError(f"{display(target)} is a system folder — changing everything in it "
                              "would lock the server up")
    # a folder nobody may enter helps no one: whoever may read it may open it
    folders = value | (value & 0o444) >> 2
    os.chmod(target, folders)
    for base, dirs, names in os.walk(target):
        for name in dirs + names:
            full = os.path.join(base, name)
            if not os.path.islink(full):
                os.chmod(full, folders if name in dirs else value)
    return _stat_info(target)


def changed() -> None:
    """Folder sizes measured before a change are no longer true."""
    _usage_cache.clear()


ARCHIVE_MAX = 4 * 1024 ** 3


def make_archive(path: str) -> str:
    """A folder as one zip file (in a temp dir), to share or save on the phone."""
    import tempfile
    import zipfile

    src = resolve(path)
    if not os.path.isdir(src):
        raise FileNotFoundError("not a folder")
    if ai.is_protected_path(src):
        raise PermissionError("this holds PocketADM's own credentials")
    folder = tempfile.mkdtemp(prefix="pocketadm-zip-")
    out = os.path.join(folder, (os.path.basename(src) or "server") + ".zip")
    total = 0
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True,
                             strict_timestamps=False) as zf:
            for dirpath, dirnames, filenames in os.walk(src):
                dirnames[:] = [d for d in dirnames
                               if not os.path.islink(os.path.join(dirpath, d))
                               and display(os.path.join(dirpath, d)) not in NO_WRITE]
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    if os.path.islink(full) or ai.is_protected_path(full) or not os.path.isfile(full):
                        continue
                    try:
                        size = os.path.getsize(full)
                    except OSError:
                        continue
                    total += size
                    if total > ARCHIVE_MAX:
                        raise ValueError("the folder is too large to download at once (4 GB)")
                    _need_space(folder, size)
                    try:
                        zf.write(full, os.path.relpath(full, os.path.dirname(src)))
                    except FileNotFoundError:
                        continue                      # deleted while we were reading
                    except PermissionError:
                        continue
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return out


EXTRACT_FILES = 200_000


def extract(path: str) -> dict:
    """Unpack a zip or tar archive next to itself, into a folder of its name.
    What it would unpack to is held against the free space as it goes: a small
    file can claim to contain petabytes."""
    import tarfile
    import zipfile
    src = resolve(path)
    if not os.path.isfile(src):
        raise FileNotFoundError("not a file")
    base = os.path.dirname(src)
    name = os.path.basename(src)
    for suffix in (".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar", ".zip"):
        if name.lower().endswith(suffix):
            stem = name[:-len(suffix)] or "archive"
            break
    else:
        raise ValueError("only zip and tar archives can be unpacked here")
    target = os.path.join(base, stem)
    n = 1
    while os.path.lexists(target):
        n += 1
        target = os.path.join(base, f"{stem} {n}")
    check_writable(target)
    st = os.statvfs(base)
    room = st.f_bavail * st.f_frsize - min(1024 ** 3, st.f_blocks * st.f_frsize // 20)

    def fits(count: int, size: int) -> None:
        if count > EXTRACT_FILES:
            raise ValueError("the archive holds too many files to unpack here")
        if size > room:
            raise OSError(errno.ENOSPC, "unpacked, this archive does not fit on the drive")

    os.mkdir(target, 0o755)
    try:
        if name.lower().endswith(".zip"):
            with zipfile.ZipFile(src) as zf:
                members = zf.infolist()
                fits(len(members), sum(m.file_size for m in members))
                inside = os.path.realpath(target) + os.sep
                for m in members:
                    if m.flag_bits & 1:
                        raise ValueError("the archive is protected with a password")
                    if not (os.path.realpath(os.path.join(target, m.filename)) + os.sep).startswith(inside):
                        raise ValueError("the archive points outside its folder")
                zf.extractall(target)
        else:
            count = size = 0
            with tarfile.open(src) as tf:
                for member in tf:
                    count += 1
                    size += member.size
                    fits(count, size)
                    try:
                        tf.extract(member, target, filter="data")
                    except tarfile.FilterError:
                        raise ValueError("the archive points outside its folder") from None
    except (zipfile.BadZipFile, tarfile.ReadError, EOFError) as e:
        shutil.rmtree(target, ignore_errors=True)
        raise ValueError("the archive is damaged or not what its name says") from e
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    for dirpath, dirnames, filenames in os.walk(target):
        for entry in [dirpath] + [os.path.join(dirpath, f) for f in filenames]:
            _inherit_owner(entry, base)
    changed()
    return {"path": target, "display": display(target)}


def start() -> dict:
    """Where the browser opens: the whole server when PocketADM may see it
    (like an editor opened on /), otherwise the folders it may show."""
    allowed = roots()
    whole = HOST or "/"
    if real(whole) in allowed:
        return {"path": whole, "display": "/", "roots": allowed, "whole_server": True}
    if len(allowed) == 1:
        return {"path": allowed[0], "display": display(allowed[0]), "roots": allowed,
                "whole_server": False}
    return {"path": "", "display": "", "roots": allowed, "whole_server": False}
