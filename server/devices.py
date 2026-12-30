"""The devices signed in to this server, each with a sign-in of its own.

A lost phone must not mean changing the password everywhere: every sign-in is
listed with its name, address and when it was last seen, and can be ended by
itself — its token stops working, its open chat and terminal connections close
and it gets no more notifications.

A sign-in lasts as long as it is used: 30 days without a request end it, a year
ends it in any case. Tokens from before 0.27 know nothing about devices; they
are listed as soon as they are used and can be ended the same way.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
import weakref

from . import config, store

FILE = config.DATA_DIR / "sessions.json"
IDLE = 30 * 86400
MAX_AGE = 365 * 86400
SAVE_EVERY = 300                # "last seen" is not worth a disk write per request

_lock = threading.RLock()
_state: dict | None = None      # {"devices": {id: record}, "ended": {id: when}}
_saved = 0.0
_sockets: dict[str, "weakref.WeakSet"] = {}


def _load() -> dict:
    global _state
    if _state is None:
        data = store.read_json(FILE, {}, backup=True)
        data = data if isinstance(data, dict) else {}
        _state = {"devices": data.get("devices") or {}, "ended": data.get("ended") or {}}
    return _state


def _save() -> None:
    global _saved
    state, now = _load(), time.time()
    for sid, d in list(state["devices"].items()):
        if _over(d, now):
            state["devices"].pop(sid)
    state["ended"] = {k: t for k, t in state["ended"].items() if now - t < MAX_AGE}
    try:
        store.write_json(FILE, state, backup=True)
        _saved = now
    except OSError:
        pass


def _over(d: dict, now: float) -> bool:
    return now - d.get("last", 0) > IDLE or now - d.get("created", 0) > MAX_AGE


# ------------------------------------------------------------- names

_BROWSERS = (("Edg", "Edge"), ("OPR", "Opera"), ("Vivaldi", "Vivaldi"), ("Firefox", "Firefox"),
             ("FxiOS", "Firefox"), ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))
_SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
            ("CrOS", "Chromebook"), ("Macintosh", "Mac"), ("Linux", "Linux"))


def describe(agent: str) -> tuple[str, str]:
    """(name, kind) of a device from its User-Agent, e.g. "Safari on iPhone"."""
    agent = agent or ""
    if re.match(r"PocketADM", agent) or "CFNetwork" in agent:
        return "PocketADM app", "phone"
    system = next((name for key, name in _SYSTEMS if key in agent), "")
    browser = next((name for key, name in _BROWSERS if key in agent), "")
    kind = "phone" if system in ("iPhone", "Android") else "tablet" if system == "iPad" else "computer"
    if browser and system:
        return f"{browser} on {system}", kind
    return browser or system or (agent.split("/")[0][:40] or "Unknown device"), kind


# ------------------------------------------------------------- signing in and out

def add(agent: str, ip: str, via: str, name: str = "") -> str:
    """Remember a new sign-in; returns its id, which goes into the token."""
    found, kind = describe(agent)
    now = time.time()
    with _lock:
        sid = secrets.token_hex(8)
        _load()["devices"][sid] = {"name": (name or "").strip()[:60] or found, "agent": found,
                                   "kind": kind, "via": via, "ip": ip, "created": now, "last": now}
        _save()
    return sid


def id_of(token: dict) -> str:
    """The device a token belongs to ("" for the short-lived ones PocketADM's
    own command line signs)."""
    if token.get("sid"):
        return token["sid"]
    if token.get("once"):
        return ""
    return "t" + hashlib.sha256(str(token.get("n", "")).encode()).hexdigest()[:15]


def valid(token: dict) -> bool:
    """Whether the sign-in behind a correctly signed token still stands."""
    now = time.time()
    fresh = token.get("exp", 0) > now
    sid = id_of(token)
    if not sid:
        return fresh
    with _lock:
        state = _load()
        if sid in state["ended"]:
            return False
        d = state["devices"].get(sid)
        if d:
            return not _over(d, now)
        return fresh and not token.get("sid")


def known(sid: str) -> bool:
    """Whether a device is still signed in."""
    if config.DEMO:
        return True
    with _lock:
        d = _load()["devices"].get(sid)
        return bool(d) and not _over(d, time.time())


def seen(token: dict, agent: str = "", ip: str = "") -> str:
    """Note that a device is in use. Returns its id."""
    sid = id_of(token)
    if not sid or config.DEMO:
        return sid
    now = time.time()
    with _lock:
        devices = _load()["devices"]
        d = devices.get(sid)
        if d is None:
            if token.get("sid"):
                return sid
            found, kind = describe(agent)
            d = devices[sid] = {"name": found, "agent": found, "kind": kind, "via": "",
                                "ip": ip, "created": now, "last": 0}
        moved = bool(ip) and d.get("ip") != ip
        d["last"] = now
        if ip:
            d["ip"] = ip
        if moved or now - _saved > SAVE_EVERY:
            _save()
    return sid


def listing(current: str = "") -> list[dict]:
    from . import push
    phones = {p.get("device") for p in push.registered()}
    now = time.time()
    with _lock:
        out = [{"id": sid, **{k: d.get(k) for k in ("name", "agent", "kind", "via", "ip", "created", "last")},
                "current": sid == current, "push": sid in phones,
                "online": bool(_sockets.get(sid)) or now - d.get("last", 0) < 90}
               for sid, d in _load()["devices"].items() if not _over(d, now)]
    return sorted(out, key=lambda d: (not d["current"], -d["last"]))


def rename(sid: str, name: str) -> bool:
    with _lock:
        d = _load()["devices"].get(sid)
        if not d or not name.strip():
            return False
        d["name"] = name.strip()[:60]
        _save()
    return True


def end(sid: str) -> dict | None:
    """Sign one device out, now. Returns what it was."""
    from . import push
    with _lock:
        state = _load()
        d = state["devices"].pop(sid, None)
        if not d:
            return None
        state["ended"][sid] = time.time()
        _save()
    push.forget(sid)
    _hang_up(sid)
    return d


def end_others(keep: str = "") -> int:
    """Sign every device out except `keep`."""
    with _lock:
        others = [sid for sid in _load()["devices"] if sid != keep]
    for sid in others:
        end(sid)
    for sid in [s for s in _sockets if s != keep]:      # connections older than the list
        _hang_up(sid)
    return len(others)


# ------------------------------------------------------------- open connections

def attach(sid: str, ws) -> None:
    _sockets.setdefault(sid, weakref.WeakSet()).add(ws)


def _hang_up(sid: str) -> None:
    import asyncio

    from . import tasks

    async def close(ws) -> None:
        try:
            await ws.close(code=4401)
        except Exception:  # noqa: BLE001 — it was gone already
            pass

    async def close_all(sockets) -> None:
        await asyncio.gather(*(close(ws) for ws in sockets))
    sockets = list(_sockets.pop(sid, ()))
    if not sockets:
        return
    try:
        tasks.spawn(close_all(sockets))
    except RuntimeError:                 # no loop: nothing can be connected either
        pass
