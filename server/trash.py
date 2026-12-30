"""The file manager's trash: deleting on a phone must survive a slip.

A deleted file is renamed into a trash on the same drive, so it costs no space
and no time however large it is. The layout is the freedesktop.org one
(`files/` + `info/*.trashinfo`), so the server's own tools (`gio trash`,
`trash-cli`) see the same items: root's `~/.local/share/Trash` for the drive
that holds it, `.Trash-0` at the top of every other drive.

Items PocketADM put there are removed for good after KEEP_DAYS; what somebody
else threw away is listed and can be restored, but never purged on its own.
"""
from __future__ import annotations

import errno
import os
import secrets
import shutil
import stat
import time
from datetime import datetime
from urllib.parse import quote, unquote

KEEP_DAYS = 30
MARK = "X-PocketADM"

_sizes: dict[str, int] = {}


class Unavailable(OSError):
    """This drive cannot hold a trash (read-only, full, or no such rights)."""


def _files():
    from . import files
    return files


def container_mounts() -> list[str]:
    """Every mount point as this process sees it, longest first."""
    try:
        with open("/proc/self/mountinfo") as fh:
            points = {line.split()[4].replace("\\040", " ") for line in fh if len(line.split()) > 4}
    except OSError:
        points = {"/"}
    return sorted(points, key=len, reverse=True)


def _mount_of(path: str) -> str:
    for point in container_mounts():
        if path == point or path.startswith(point.rstrip("/") + "/"):
            return point
    return "/"


def _root() -> str:
    host = _files().HOST
    return os.path.realpath(host) if host else "/"


def _home_trash() -> str:
    root = _root()
    home = "/root" if root != "/" else os.path.expanduser("~")
    return os.path.join(root, home.lstrip("/"), ".local/share/Trash")


def dir_for(path: str) -> str:
    """The trash on the same drive as `path`."""
    root = _root()
    inside = root.rstrip("/") + "/"
    if not path.startswith(inside):
        raise Unavailable(errno.EXDEV, "there is no trash for PocketADM's own folders")
    top = _mount_of(os.path.dirname(path))
    if not (top == root or top.startswith(inside)):
        top = root
    home = _home_trash()
    if _mount_of(home) == _mount_of(os.path.dirname(path)):
        return home
    return os.path.join(top, f".Trash-{os.getuid()}")


def holds(path: str) -> bool:
    """Whether `path` lies in a trash (deleting it there is for good)."""
    return any(path == d or path.startswith(d + "/") for d in dirs())


def _prepare(trash: str) -> None:
    os.makedirs(os.path.dirname(trash), mode=0o700, exist_ok=True)
    # A planted link or somebody else's folder would let them collect (or
    # redirect) whatever root deletes. Drives without owners (exFAT) report one
    # user for everything, the top folder included.
    trusted = {os.getuid(), os.stat(os.path.dirname(trash)).st_uid}
    for d in (trash, os.path.join(trash, "files"), os.path.join(trash, "info")):
        os.makedirs(d, mode=0o700, exist_ok=True)
        st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in trusted:
            raise Unavailable(errno.EPERM, f"{_files().display(d)} is not a folder of this user")


def put(path: str) -> dict:
    """Move a file, folder or link to the trash. Returns {id, name, display}."""
    files = _files()
    name = os.path.basename(path.rstrip("/"))
    try:
        trash = dir_for(path)
        _prepare(trash)
        key, n = name, 1
        while True:
            info = os.path.join(trash, "info", key + ".trashinfo")
            try:
                fd = os.open(info, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                break
            except FileExistsError:
                n += 1
                key = f"{name}.{n}" if n < 50 else f"{name}.{secrets.token_hex(4)}"
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("[Trash Info]\n"
                         f"Path={quote(files.display(path), safe='/')}\n"
                         f"DeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n"
                         f"{MARK}={int(time.time())}\n")
            os.rename(path, os.path.join(trash, "files", key))
        except BaseException:
            os.unlink(info)
            raise
    except FileNotFoundError:
        raise
    except Unavailable:
        raise
    except OSError as e:
        raise Unavailable(e.errno or errno.EIO, "this drive cannot keep a trash "
                          f"({(e.strerror or str(e)).lower()})") from e
    return {"id": _id(trash, key), "name": name, "display": files.display(path)}


def _id(trash: str, key: str) -> str:
    return _files().display(os.path.join(trash, "files", key))


def dirs() -> list[str]:
    """The trashes that exist on the server's drives."""
    root = _root()
    out = [_home_trash()]
    for point in container_mounts():
        if point == root or point.startswith(root.rstrip("/") + "/"):
            out.append(os.path.join(point, f".Trash-{os.getuid()}"))
    return [d for d in dict.fromkeys(out)
            if os.path.isdir(os.path.join(d, "files")) and os.path.isdir(os.path.join(d, "info"))
            and not os.path.islink(d)]


def _browsable(origin: str) -> bool:
    """Whether something came from a folder PocketADM may show: with browsing
    limited to some folders, the rest of root's trash is not its business."""
    files = _files()
    return bool(origin) and files.within(files.real(files.HOST + origin, last=False), files.roots())


def _read_info(trash: str, key: str) -> dict | None:
    try:
        with open(os.path.join(trash, "info", key + ".trashinfo"), encoding="utf-8") as fh:
            fields = dict(line.rstrip("\n").split("=", 1) for line in fh if "=" in line)
    except (OSError, ValueError):
        return None
    origin = unquote(fields.get("Path", ""))
    if not origin:
        return None
    if not origin.startswith("/"):          # relative to the drive (other tools)
        origin = _files().display(os.path.join(os.path.dirname(trash), origin))
    mark = fields.get(MARK, "")
    try:
        when = float(mark) if mark else datetime.fromisoformat(fields.get("DeletionDate", "")).timestamp()
    except ValueError:
        when = 0.0
    return {"origin": origin, "deleted": when, "ours": bool(mark)}


def _size(path: str, deadline: float) -> int | None:
    """Bytes held by an item, or None when counting took too long."""
    if path in _sizes:
        return _sizes[path]
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size
    total = 0
    for base, _, names in os.walk(path):
        if time.monotonic() > deadline:
            return None
        for name in names:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    _sizes[path] = total
    return total


def listing() -> dict:
    files = _files()
    items, deadline = [], time.monotonic() + 3.0
    for trash in dirs():
        try:
            keys = os.listdir(os.path.join(trash, "files"))
        except OSError:
            continue
        for key in keys:
            full = os.path.join(trash, "files", key)
            info = _read_info(trash, key)
            if not info or not _browsable(info["origin"]):
                continue
            name = os.path.basename(info["origin"]) or key
            is_dir = os.path.isdir(full) and not os.path.islink(full)
            items.append({
                "id": files.display(full), "name": name, "origin": info["origin"],
                "folder": os.path.dirname(info["origin"]), "deleted": info["deleted"],
                "dir": is_dir, "kind": "folder" if is_dir else files.file_kind(name),
                "size": _size(full, deadline),
                "expires": info["deleted"] + KEEP_DAYS * 86400 if info["ours"] else None})
    items.sort(key=lambda i: -i["deleted"])
    return {"items": items, "total": sum(i["size"] or 0 for i in items),
            "complete": all(i["size"] is not None for i in items), "keep_days": KEEP_DAYS}


def _locate(item: str) -> tuple[str, str]:
    """(trash dir, key) of an item id — only ever something inside a trash."""
    files = _files()
    for trash in dirs():
        prefix = files.display(os.path.join(trash, "files")) + "/"
        if item.startswith(prefix):
            key = item[len(prefix):]
            if not key or "/" in key or key in (".", "..") \
                    or not os.path.lexists(os.path.join(trash, "files", key)):
                break
            info = _read_info(trash, key)
            if info and _browsable(info["origin"]):
                return trash, key
            raise PermissionError("outside the folders PocketADM may browse")
    raise FileNotFoundError("that is no longer in the trash")


def restore(ids: list[str]) -> dict:
    """Put items back where they were; next to it under a new name when
    something else has taken the place."""
    files = _files()
    done = []
    for item in ids:
        trash, key = _locate(item)
        origin = _read_info(trash, key)["origin"]
        target = files.real(files.HOST + origin, last=False)
        parent = os.path.dirname(target)
        files.check_writable(target)
        os.makedirs(parent, exist_ok=True)
        stem, ext = os.path.splitext(os.path.basename(target))
        n = 1
        while os.path.lexists(target):
            n += 1
            target = os.path.join(parent, f"{stem} (restored{'' if n == 2 else f' {n - 1}'}){ext}")
        shutil.move(os.path.join(trash, "files", key), target)
        _forget(trash, key)
        done.append({"display": files.display(target), "path": target})
    files.changed()
    return {"restored": done}


def _forget(trash: str, key: str) -> None:
    _sizes.pop(os.path.join(trash, "files", key), None)
    try:
        os.unlink(os.path.join(trash, "info", key + ".trashinfo"))
    except OSError:
        pass


def _destroy(trash: str, key: str) -> None:
    full = os.path.join(trash, "files", key)
    if os.path.isdir(full) and not os.path.islink(full):
        shutil.rmtree(full)
    elif os.path.lexists(full):
        os.unlink(full)
    _forget(trash, key)


def empty(ids: list[str] | None = None) -> dict:
    """Delete items for good — the given ones, or everything."""
    if ids is None:
        ids = [i["id"] for i in listing()["items"]]
    chosen = [_locate(i) for i in ids]
    for trash, key in chosen:
        _destroy(trash, key)
    _files().changed()
    return {"removed": len(chosen)}


def purge(now: float | None = None) -> int:
    """Remove what PocketADM put here more than KEEP_DAYS ago."""
    cutoff = (now or time.time()) - KEEP_DAYS * 86400
    removed = 0
    for trash in dirs():
        for entry in os.listdir(os.path.join(trash, "info")):
            key = entry.removesuffix(".trashinfo")
            info = _read_info(trash, key)
            if info and info["ours"] and info["deleted"] < cutoff:
                try:
                    _destroy(trash, key)
                    removed += 1
                except OSError:
                    continue
    return removed
