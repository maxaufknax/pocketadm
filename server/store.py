"""State files that survive a crash.

PocketADM keeps its state in small files under DATA_DIR. Writing one in place
means a full disk, a power cut or a `docker kill` halfway through leaves half a
file, and half a settings.json used to read as *no settings*: two-factor sign-in
off, revoked sessions valid again, every key gone. So a state file is written
next to its target, flushed to disk and renamed over it. A reader sees the old
file or the new one, never a torn one.

`write_json(..., backup=True)` also keeps the last good version as `<name>.bak`,
and `read_json(..., backup=True)` falls back to it.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path


class Damaged(Exception):
    """A state file exists but cannot be read, and neither can its backup."""


def write_atomic(path: Path | str, data: str | bytes, mode: int = 0o600) -> None:
    path = Path(path)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)              # the umask may have narrowed it
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def backup_path(path: Path | str) -> Path:
    path = Path(path)
    return path.with_name(path.name + ".bak")


def write_json(path: Path | str, value, *, mode: int = 0o600, indent: int | None = None,
               backup: bool = False) -> None:
    path = Path(path)
    # serialise first: a value that cannot be written must not cost the old file
    text = json.dumps(value, ensure_ascii=False, indent=indent)
    if backup:
        try:
            current = path.read_text(encoding="utf-8")
            json.loads(current)          # only a good file is worth keeping
            write_atomic(backup_path(path), current, mode)
        except (OSError, ValueError):
            pass
    write_atomic(path, text, mode)


def read_json(path: Path | str, default=None, *, backup: bool = False, strict: bool = False):
    """The file's value, or `default` when there is none.

    With `backup`, a damaged file is set aside as `<name>.damaged-<time>` and the
    last good version takes its place. With `strict`, damage that cannot be
    repaired raises `Damaged` instead of quietly reading as `default`."""
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        damaged = False
    except (OSError, ValueError):
        damaged = True
    if backup:
        try:
            value = json.loads(backup_path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        else:
            if damaged:
                try:
                    os.replace(path, path.with_name(f"{path.name}.damaged-{int(time.time())}"))
                    write_json(path, value)
                except OSError:
                    pass
                return value
            # no file but a backup: it was deleted on purpose (a reset)
    if damaged and strict:
        raise Damaged(f"{path} is damaged and has no readable backup")
    return default
