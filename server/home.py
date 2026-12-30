"""The Home screen: what needs a decision, the way into every app, and what
happened while nobody was looking.

One request instead of a dozen, built from what the other modules already know.
Nothing expensive runs here: registries, reports and proxies are read from
their caches, so the first screen is there at once."""
from __future__ import annotations

import asyncio
import re
import time

from . import activity, config, dockerapi, files, inventory, permissions, reports, servicegroups, updates

STOPPED_ON_PURPOSE = {0, 130, 137, 143}      # finished, Ctrl-C, docker stop
CRASH_NEWS = 7 * 86400                       # an older crash is a decision, not news
# published ports that speak something else than a web page
NOT_WEB = {21, 22, 23, 25, 53, 110, 123, 143, 389, 445, 465, 514, 587, 636, 853, 993, 995, 1194, 1433,
           1521, 1883, 2375, 2376, 3306, 3389, 3478, 5349, 5432, 5672, 6379, 6881, 8883, 9092,
           11211, 19132, 25565, 25575, 27017, 51820, 51821}
SUPPORT = {"Database", "Cache"}
# findings of the health report that Home shows from fresher data
SHOWN_HERE = {"unhealthy", "restart-loop", "restarts", "disk", "docker-updates", "apt", "app-2fa"}

_domains: dict = {"time": 0.0, "list": [], "names": ()}
_domains_lock = asyncio.Lock()


async def domains(containers: list[dict]) -> list[dict]:
    """The proxy's domains, at most five minutes old."""
    names = tuple(sorted(c["name"] for c in containers))
    async with _domains_lock:
        if time.time() - _domains["time"] > 300 or names != _domains["names"]:
            if config.DEMO:
                found = (await inventory.build())["domains"]
            else:
                found = await inventory._domains(containers)
            _domains.update(time=time.time(), list=found, names=names)
    return _domains["list"]


def forget_domains() -> None:
    _domains["time"] = 0.0


def _ago(status: str) -> float | None:
    """Seconds since a container stopped, from Docker's "Exited (1) 3 hours ago"."""
    m = re.search(r"(\d+|an?|About an?)\s+(second|minute|hour|day|week|month|year)s? ago", status or "")
    if not m:
        return 1.0 if "Less than" in (status or "") else None
    n = int(m.group(1)) if m.group(1).isdigit() else 1
    return n * {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800,
                "month": 2592000, "year": 31536000}[m.group(2)]


def _exit_code(status: str) -> int:
    m = re.match(r"Exited \((\d+)\)", status or "")
    return int(m.group(1)) if m else 0


def broken(groups: list[dict]) -> list[dict]:
    """Apps that do not work right now. Something stopped on purpose is not one."""
    out = []
    for g in groups:
        worst = None
        for c in g["containers"]:
            code, since = _exit_code(c.get("status", "")), _ago(c.get("status", ""))
            name = c.get("display_name") or c["name"]
            name = "It" if name == g["name"] else name          # the title says it already
            if c["state"] == "restarting":
                found = ("crit", f"{name} keeps crashing and starting again")
            elif c["state"] == "dead":
                found = ("crit", f"{name} is dead: Docker could not clean it up")
            elif c.get("health") == "unhealthy":
                found = ("warn", f"{name} runs, but reports that it is not healthy")
            elif c["state"] == "exited" and code not in STOPPED_ON_PURPOSE and (since or 0) < CRASH_NEWS:
                found = ("crit" if c["id"] == g.get("primary") else "warn", f"{name} crashed (exit code {code})")
            else:
                continue
            if worst is None or (worst[0] != "crit" and found[0] == "crit"):
                worst = (*found, c)
        if worst:
            severity, text, c = worst
            out.append({"id": f"app:{g['id']}:{text}", "severity": severity, "icon": "box", "title": g["name"],
                        "text": text, "action": {"kind": "app", "target": g["id"], "container": c["id"],
                                                 "label": "Look into it"}})
    return out


def _full_drives() -> list[dict]:
    out = []
    try:
        drives = files.storage()["filesystems"]
    except Exception:
        return out
    for d in drives:
        pct = d.get("percent") or 0
        if pct < 90 or d.get("kind") == "network" or not d.get("total"):
            continue
        name = d.get("label") or ("The system disk" if d["mount"] == "/" else d["mount"])
        out.append({"id": f"disk:{d['mount']}:{int(pct)}", "severity": "crit" if pct >= 96 else "warn",
                    "icon": "hard-drive", "title": f"{name} is {pct:.0f} % full",
                    "text": f"{d['free'] / 1e9:.1f} GB left. Databases stop working when it is full.",
                    "action": {"kind": "usage", "target": d.get("path") or d["mount"], "label": "See what uses it"}})
    return out


def _findings() -> list[dict]:
    report = reports.latest_report()
    if not report:
        return []
    open_ = [c for c in report["checks"] if c["status"] in ("crit", "warn") and c["id"] not in SHOWN_HERE
             and not c["id"].startswith("perm-")]
    out = [{"id": f"check:{c['id']}", "severity": "crit", "icon": c.get("icon", "shield"), "title": c["title"],
            "text": c["summary"], "action": {"kind": "health", "target": "checks", "label": "Fix it"}}
           for c in open_ if c["status"] == "crit"]
    warn = [c for c in open_ if c["status"] == "warn"]
    if warn:
        out.append({"id": "checks:" + ",".join(sorted(c["id"] for c in warn)), "severity": "info", "icon": "shield-check",
                    "title": warn[0]["title"] if len(warn) == 1 else f"{len(warn)} things could be safer or better",
                    "text": warn[0]["summary"] if len(warn) == 1 else ", ".join(c["title"] for c in warn[:4]),
                    "action": {"kind": "health", "target": "checks", "label": "Look"}})
    return out


def _updates() -> list[dict]:
    rows = [u for u in (updates._cache.get("result") or [])
            if u.get("update_available") and not u.get("ignored") and not u.get("held")]
    if not rows:
        return []
    important = [u for u in rows if u.get("priority") == "high"]
    names = ", ".join(u["label"] for u in (important or rows)[:4]) + (" …" if len(important or rows) > 4 else "")
    title = (f"{len(rows)} update{'s' if len(rows) > 1 else ''} available" if not important
             else f"{len(important)} important update{'s' if len(important) > 1 else ''}")
    return [{"id": "updates:" + ",".join(sorted(u["image"] + u.get("remote_digest", "") for u in rows)),
             "severity": "warn" if important else "info", "icon": "arrow-up-circle", "title": title, "text": names,
             "action": {"kind": "health", "target": "updates", "label": "Review"}}]


def _assistant() -> list[dict]:
    from .sessions import manager
    out = []
    for s in list(manager._sessions.values()):
        title = s.chat.get("title") or ""
        if s.pending or s.paused:
            out.append({"id": f"chat:{s.chat_id}:{','.join(s.pending) or 'paused'}", "severity": "warn", "icon": "sparkles",
                        "title": "The assistant waits for you",
                        "text": ("It wants to do something that needs your OK" if s.pending
                                 else "It paused and asks whether to go on") + (f": {title}" if title else ""),
                        "action": {"kind": "chat", "target": s.chat_id, "label": "Answer"}})
    n = permissions.open_count()
    if n:
        out.append({"id": f"permissions:{n}", "severity": "info", "icon": "lock", "title": "The assistant needs a permission",
                    "text": f"{n} task{'s' if n > 1 else ''} could not be finished without it",
                    "action": {"kind": "settings", "target": "agent", "label": "Look"}})
    return out


def web_port(containers: list[dict], primary: str | None = None) -> int:
    """The port other devices reach the app's page at, 0 when there is none."""
    for c in sorted(containers, key=lambda c: c["id"] != primary):
        if (c.get("service") or {}).get("category") in SUPPORT or c.get("role") in ("Database", "Cache"):
            continue
        for p in sorted(c.get("ports") or [], key=lambda p: p["public"]):
            if p.get("type", "tcp") == "tcp" and p.get("ip") not in ("127.0.0.1", "::1") \
                    and p["public"] not in NOT_WEB and p["private"] not in NOT_WEB:
                return p["public"]
    return 0


def web_address(names: set[str], found: list[dict]) -> dict:
    """The proxy's domain for any of these containers: encrypted first, then short."""
    mine = [d for d in found if d.get("enabled") and not d.get("redirect") and d.get("service") in names
            and "*" not in d["domain"]]
    best = min(mine, key=lambda d: (not d.get("tls"), len(d["domain"])), default=None)
    return {"domain": best["domain"], "url": ("https://" if best.get("tls") else "http://") + best["domain"]} \
        if best else {"domain": "", "url": ""}


def tiles(groups: list[dict], found: list[dict]) -> list[dict]:
    """Every app with a page of its own, with the address to open it: its domain,
    otherwise the port it publishes."""
    hidden = set(config.settings.get("home_hidden") or [])
    out = []
    for g in groups:
        address = web_address({c["name"] for c in g["containers"]}, found)
        port = web_port(g["containers"], g.get("primary"))
        if not address["url"] and not port:
            continue
        primary = next((c for c in g["containers"] if c["id"] == g.get("primary")), g["containers"][0])
        if primary.get("mounts_docker_sock") and "pocketadm" in g["id"] or g["id"] in ("helmsman", "pocketadm"):
            continue                                    # this is where you already are
        out.append({"id": g["id"], "name": g["name"], "icon": g.get("icon", ""), "category": g.get("category", ""),
                    "icon_names": g.get("icon_names", []), "state": g.get("state", ""), "running": g["running"], "total": g["total"],
                    **address, "port": port, "hidden": g["id"] in hidden})
    return sorted(out, key=lambda t: t["name"].lower())


def _news(since: float) -> dict:
    """What happened since the last visit: the notable moments, and how much of
    everything else there was."""
    since = max(since, time.time() - 14 * 86400)
    rows = [e for e in activity.recent(600)["events"] if e["t"] > since]
    notable = [e for e in rows if e["severity"] in ("warn", "crit")
               or e["kind"] in ("pocketadm.update_apply", "pocketadm.app_install", "pocketadm.snapshot_rollback",
                                "pocketadm.login", "pocketadm.pair_claim", "docker.health", "system.boot")]
    seen, top = set(), []
    for e in notable:
        key = (e["kind"], e["target"] or e["title"])
        if key in seen:
            continue
        seen.add(key)
        top.append({**e, "times": sum(1 for o in notable if (o["kind"], o["target"] or o["title"]) == key)})
    return {"since": since, "total": len(rows), "problems": sum(e["severity"] in ("warn", "crit") for e in rows),
            "events": top[:5]}


async def build(since: float = 0) -> dict:
    containers = [c for c in await dockerapi.list_containers() if not c.get("helper")] \
        if await dockerapi.available() else []
    await servicegroups.resolve_images(containers)
    groups = servicegroups.annotate(containers)
    found, drives, findings = await asyncio.gather(
        domains(containers), asyncio.to_thread(_full_drives), asyncio.to_thread(_findings))
    from . import appbackup                 # it needs the app store, which needs this
    attention = _assistant() + broken(groups) + drives + appbackup.attention() + findings + _updates()
    rank = {"crit": 0, "warn": 1, "info": 2}
    attention.sort(key=lambda a: rank[a["severity"]])
    checked = (reports.latest_report() or {}).get("time")
    return {"time": time.time(), "attention": attention, "apps": tiles(groups, found),
            "running": sum(c["state"] == "running" for c in containers), "containers": len(containers),
            "docker": bool(containers) or await dockerapi.available(), "checked": checked,
            "news": _news(since) if since else None}
