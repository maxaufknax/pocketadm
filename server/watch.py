"""The watch: a background agent that writes to you when something on the
server is worth knowing — like a colleague who keeps an eye on it for you.

It replaces the fixed Sentinel loops (a security, update or health digest every
few hours, each one a report you stop reading) with one agent that decides for
itself whether a message is worth sending:

  * Rounds — every few hours it looks around with read-only tools and either
    writes a short message or stays silent. Most rounds end silent.
  * Incidents — warnings in the live activity feed (a container that died, a
    unit that failed, the internet that dropped, a burst of failed logins) and
    thresholds (a filling disk, memory pressure) start an investigation within
    minutes; related events are bundled into one look.
  * A short look back on Sunday evening, if there is something to say.

Guardrails live in code, not in the prompt: quiet hours (only critical messages
get through), a daily limit per importance, pauses, muted topics, a monthly
budget, and no second message on a topic within twelve hours unless it got
worse. The agent can only read — every command passes the same read-only gate
as the Sentinel loops (agents.sentinel_may_run).

Messages land in the watch's channel in the app (channel.py) — a conversation
the user can answer, ask questions in and tell the watch to be quieter — as a
push notification on the phones that asked for one (push.py), and, if set up,
in ntfy and a Matrix room (Element). The agent runs on whatever AI the user
chose for it (the "watch" route): an API key, a local model, or a subscription
through its CLI.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from datetime import datetime

import httpx

from . import (accounts, activity, agents, ai, audit, channel, config, engines, probes, push,
               store)

STATE_FILE = config.DATA_DIR / "watch_state.json"

DEFAULTS = {
    "enabled": False,
    "lang": "",                  # "" = English; "de", "fr", … — the app proposes the phone's
    "timezone": "",              # IANA name for quiet hours; "" = the server's own
    "interval_min": 180,         # rounds; 0 = only react to events
    "quiet_start": "23:00",
    "quiet_end": "07:30",
    "info_per_day": 3,
    "important_per_day": 8,
    "weekly": True,
    "knowledge": "",             # what the user wants it to know about this server
    "budget_usd": 5.0,           # per 30 days; 0 = no limit
    "push_min": "important",     # lowest importance pushed to ntfy/Matrix
    "ntfy_url": "",
    "matrix_homeserver": "",
    "matrix_room": "",
    "matrix_token": "",          # secret: never sent back to a client
    "sites": "",                 # public sites to check (probes.py); "" = the proxy's TLS sites
    "paused_until": 0,
    "mutes": [],                 # [{"topic", "until", "note"}]
}
IMPORTANCE = ("critical", "important", "info")
STATUS_OF = {"critical": "crit", "important": "warn", "info": "info"}
RANK = {"info": 0, "important": 1, "critical": 2}
REPEAT_WINDOW = 24 * 3600        # the same thing again only after a day, unless it got worse
CRITICAL_REPEAT = 6 * 3600
DEBOUNCE = 180                   # seconds of collecting related events before a look
MAX_STEPS = 10
MAX_LOOKS = 12                   # commands and file reads per run: one thing thoroughly

LENSES = [
    "containers: crashes, restarts, unhealthy services and error bursts in their logs",
    "capacity: disk, memory and CPU — is something filling up or getting slower?",
    "security: logins, failed attempts, bans, exposed ports, unexpected new users",
    "updates: pending image and package updates, especially security-relevant ones",
    "backups: do they run, and when did the last one finish?",
    "network: internet stability, latency, DNS and the reverse proxy",
    "the services people use most — are they healthy and reachable?",
]

LANGUAGES = {"de": "German", "en": "English", "fr": "French", "es": "Spanish",
             "it": "Italian", "nl": "Dutch", "pt": "Portuguese", "pl": "Polish"}

_task: asyncio.Task | None = None
_running = False


# ------------------------------------------------------------------ settings & state

def settings() -> dict:
    return {**DEFAULTS, **(config.settings.get("watch") or {})}


def public_settings() -> dict:
    s = settings()
    s["matrix_token_set"] = bool(s.pop("matrix_token", ""))
    s["mutes"] = [m for m in s.get("mutes") or [] if m.get("until", 0) > time.time()]
    return s


def update_settings(changes: dict) -> dict:
    current = settings()
    was_on = bool(current.get("enabled"))
    for key, value in changes.items():
        if key not in DEFAULTS or key in ("mutes", "paused_until"):
            continue
        if key == "matrix_token" and value == "":
            continue                     # "" keeps the stored token, "-" clears it
        if key == "matrix_token" and value == "-":
            value = ""
        default = DEFAULTS[key]
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int) and not isinstance(default, bool):
            value = max(0, int(value))
        elif isinstance(default, float):
            value = max(0.0, float(value))
        else:
            value = str(value)[:4000 if key == "knowledge" else 300].strip()
        current[key] = value
    if current["push_min"] not in IMPORTANCE:
        current["push_min"] = "important"
    for key in ("quiet_start", "quiet_end"):
        if not re.fullmatch(r"\d{1,2}:\d{2}", current[key] or ""):
            current[key] = DEFAULTS[key]
    config.settings["watch"] = current
    config.save_settings(config.settings)
    if current["enabled"] and not was_on:
        _replace_digests()
        welcome()
    return public_settings()


def _replace_digests() -> None:
    """The watch replaces the Sentinel digests: once it is on, the old loops
    stop (their settings stay, so turning one back on is a tap)."""
    loops = config.settings.get("agent_loops") or []
    if any(loop.get("enabled") for loop in loops):
        for loop in loops:
            loop["enabled"] = False
        config.settings["agent_loops"] = loops
        config.save_settings(config.settings)


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    for key, cap in (("sent", 200), ("memory", 40), ("ledger", 600), ("runs", 60),
                     ("feedback", 100), ("incidents", 40)):
        if key in state:
            state[key] = state[key][-cap:]
    try:
        store.write_json(STATE_FILE, state)
    except OSError:
        pass


# ------------------------------------------------------------------ guardrails

def _tz(s: dict):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(s.get("timezone") or "UTC") if s.get("timezone") else None
    except Exception:
        return None


def local_now(s: dict, now: float | None = None) -> datetime:
    tz = _tz(s)
    return datetime.fromtimestamp(now or time.time(), tz) if tz else datetime.fromtimestamp(now or time.time())


def _minutes(hhmm: str) -> int:
    h, _, m = hhmm.partition(":")
    return int(h) * 60 + int(m or 0)


def in_quiet_hours(s: dict, now: float | None = None) -> bool:
    t = local_now(s, now)
    minute = t.hour * 60 + t.minute
    start, end = _minutes(s["quiet_start"]), _minutes(s["quiet_end"])
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def sent_today(state: dict, s: dict, importance: str, now: float | None = None) -> int:
    day = local_now(s, now).date()
    return sum(1 for m in state.get("sent", [])
               if m.get("importance") == importance and local_now(s, m["t"]).date() == day)


def spent(state: dict, days: int = 30, now: float | None = None) -> float:
    cutoff = (now or time.time()) - days * 86400
    return round(sum(e.get("cost") or 0 for e in state.get("ledger", []) if e["t"] >= cutoff), 4)


def muted(s: dict, topic: str, now: float | None = None) -> bool:
    now = now or time.time()
    topic = (topic or "").lower()
    return any(m.get("until", 0) > now and m.get("topic", "").lower() in topic
               for m in s.get("mutes") or [] if m.get("topic"))


# Words that say how a thing is, not which thing it is: "backup-missing" and
# "backup-failed" are one topic.
_TOPIC_NOISE = {"pending", "missing", "fail", "failed", "failure", "failing", "down", "up", "back",
                "inactive", "error", "errors", "issue", "problem", "warning", "alert", "still",
                "again", "new", "fixed", "ok", "resolved", "expired", "expiring", "slow", "high",
                "low", "full", "and", "or", "the", "of", "on", "for", "in", "at", "to", "is",
                "not", "no", "now", "today"}
# Things that are one subject however the model words them: two messages about
# updates (images or packages) the same day are one too many.
_TOPIC_FAMILIES = (
    {"update", "upgrade", "patch", "apt", "package"},
    {"cert", "certificate", "tls", "ssl", "letsencrypt", "acme", "renewal", "renew", "challenge"},
    {"backup", "backups", "mirror", "snapshot"},
    {"dns", "dyndns", "desec", "dyn"},
)


def _topic_words(topic: str) -> set[str]:
    words = set()
    for w in re.split(r"[^a-z0-9]+", (topic or "").lower()):
        if not w or w in _TOPIC_NOISE or w.isdigit():
            continue
        words.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return words


def same_topic(a: str, b: str) -> bool:
    """Whether two topic keys name the same thing. The model makes up a key per
    message ("updates-pending", "docker-image-updates-pending"); compared
    literally, the same news went out again and again under new names."""
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    wa, wb = _topic_words(a), _topic_words(b)
    if not wa or not wb:
        return False
    if any(wa & family and wb & family for family in _TOPIC_FAMILIES):
        return True
    common = wa & wb
    if not common:
        return False
    if min(len(wa), len(wb)) >= 2 and (wa <= wb or wb <= wa):
        return True
    return len(common) / len(wa | wb) >= 0.6


def may_send(s: dict, state: dict, importance: str, topic: str,
             now: float | None = None, kind: str = "observe",
             resolves: bool = False) -> tuple[bool, str]:
    """Whether a message may go out now, and why not."""
    now = now or time.time()
    if importance not in IMPORTANCE:
        importance = "info"
    if s.get("paused_until", 0) > now and importance != "critical":
        return False, "paused"
    if muted(s, topic, now):
        return False, "muted topic"
    if importance != "critical" and in_quiet_hours(s, now):
        return False, "quiet hours"
    week = [m for m in state.get("sent", [])
            if now - m["t"] < 7 * 86400 and not m.get("resolves") and same_topic(m.get("topic"), topic)]
    # an all-clear closes something the user was told about — it is never a repeat
    if resolves and any(RANK.get(m.get("importance"), 0) >= RANK["important"] for m in week):
        return True, ""
    limit = {"info": s["info_per_day"], "important": s["important_per_day"]}.get(importance)
    if limit is not None and sent_today(state, s, importance, now) >= limit:
        return False, "daily limit"
    if week and RANK[importance] <= RANK.get(week[-1].get("importance"), 0):
        if now - week[-1]["t"] < (CRITICAL_REPEAT if importance == "critical" else REPEAT_WINDOW):
            return False, "said that already"
        # a state that stays the same is worth two mentions a week, not one a day;
        # a new incident is news again
        if kind == "observe" and importance != "critical" and len(week) >= 2:
            return False, "reminded twice this week"
    return True, ""


def budget_left(s: dict, state: dict, now: float | None = None) -> float | None:
    if not s.get("budget_usd"):
        return None
    return round(s["budget_usd"] - spent(state, 30, now), 4)


# ------------------------------------------------------------------ incidents

INVESTIGATED_FOR = 1800       # the same thing is looked into at most every 30 minutes


def _incident_key(event: dict) -> str:
    return f"{event.get('kind', '')}:{event.get('target', '')}"


def note_event(event: dict) -> None:
    """activity.push hands every warning here; the scheduler bundles them.
    PocketADM's own actions are not incidents (the rounds see them), and a
    container that keeps crashing is looked into once, not every minute."""
    if event.get("severity") not in ("warn", "crit") or event.get("source") in ("watch", "pocketadm"):
        return
    if not settings()["enabled"]:
        return
    state = load_state()
    key = _incident_key(event)
    if time.time() - (state.get("investigated") or {}).get(key, 0) < INVESTIGATED_FOR:
        return
    incidents = state.setdefault("incidents", [])
    if not incidents:
        state["first_incident_at"] = time.time()
    if any(_incident_key(e) == key for e in incidents) and len(incidents) > 5:
        return
    incidents.append({k: event.get(k) for k in ("t", "category", "kind", "title", "detail",
                                                  "severity", "target")})
    save_state(state)


def threshold_events(snapshot: dict) -> list[dict]:
    """Thresholds nobody logs: a filling disk, memory pressure."""
    out = []
    disk = (snapshot.get("disk") or {}).get("percent", 0)
    if disk >= 92:
        out.append({"category": "system", "kind": "disk.full", "severity": "crit",
                    "title": f"The system disk is {disk:.0f}% full", "target": "disk"})
    elif disk >= 85:
        out.append({"category": "system", "kind": "disk.high", "severity": "warn",
                    "title": f"The system disk is {disk:.0f}% full", "target": "disk"})
    mem = (snapshot.get("memory") or {}).get("percent", 0)
    if mem >= 95:
        out.append({"category": "system", "kind": "memory.high", "severity": "warn",
                    "title": f"Memory is {mem:.0f}% used", "target": "memory"})
    return out


# ------------------------------------------------------------------ prompts

SYSTEM = """You are the watch of PocketADM: a background agent that keeps an eye on the \
user's self-hosted server and writes to them only when something is worth knowing. The user \
runs this server for themselves (and maybe family or a few users); they are not necessarily \
a sysadmin. They want to understand what is going on and whether they need to do something.

How you write:
- {language}, informal and direct — like a chat message from a capable friend who looks after \
the server. It arrives as a push notification, so it has to make sense on a lock screen.
- Plain prose. No headings, no markdown symbols like # or **, no lists, no tables, no emojis, no \
greeting, no sign-off.
- Short: one to three sentences, at most about 50 words. The most important thing first, then \
the cause in a few words, then — only if needed — the one thing to do. Commands to copy in \
`backticks`.
- Background that does not fit (exact numbers, the log line, the steps) goes into the separate \
detail field — the user opens it when they want more. Never repeat the message there.
- Concrete numbers, times and comparisons ("since 14:20", "three times the usual") instead of \
vague words.
- Times in the user's local time ({timezone}): "since 14:20", never "since 12:20 UTC".
- Vary how you start and phrase things; do not repeat what the user already knows.

Facts:
- Every number, time, version, package, CVE, domain and path you mention comes from your tools \
or the context below, in this run. Never invent a CVE number, a release note or a version; if \
nothing you saw says an update fixes a security issue, do not say it does.
- Never say something was changed, fixed, restarted or installed unless a tool output in this \
run shows it. You cannot change anything yourself.
- Check before you call something broken: a service that ran and ended is not a failed service, \
an error line in a log is not an outage while the site answers, a certificate renewal error is \
not an expired certificate while the served certificate has days left.
- Compare disk space in free GB: tools compute the percentage differently (df leaves out \
reserved blocks), so 81 % in one place and 86 % in another can be the same disk.
- Mark guesses as guesses. When unsure, look once more or stay silent.

Normal on a Linux server, no message:
- A systemd service started by a timer shows "inactive (dead)" between runs, with \
"status=0/SUCCESS": it did its job and ended. That is how oneshot services look.
- Official images (postgres, redis, nginx …) are rebuilt every week or two with the same app \
version: routine, not a security update. "security-sensitive" in the update list means the \
software matters for security, not that its update fixes anything.
- With unattended upgrades on, Ubuntu installs security updates by itself every morning; pending \
packages are then the next morning's routine, not a to-do.
- Scanners probing /.env, /wp-login or /phpmyadmin are background noise unless one got a real \
answer.

You can only look, never change anything. If something needs doing, name the exact step or \
command the user can run — or suggest asking PocketADM's assistant to do it. Only suggest a \
command you are sure fits this server: image updates are applied in the app under Updates (with \
a snapshot to undo them), never with apt.
"""

KIND_PROMPTS = {
    "observe": """Your job now: a round. Check what is going on and decide whether the user \
should know.

Worth a message: problems and risks (outages, error bursts, failed backups or timers, security \
events with real risk, filling disks, expiring certificates, reachability problems); notable \
developments (a trend with a forecast like "the disk is full in about six weeks", a service \
using far more resources than before); now and then something genuinely useful.
Not worth a message: the normal state ("everything is fine"), things you already reported \
without anything new, states the user told you are intentional, scanner noise that got nowhere.
When something important you reported in the last days is resolved now, one short all-clear is \
worth it: say what is fine again and since when, with resolves set to true and the topic key of \
your earlier message. Only for a thing that is fully fine again — progress or news on it is no \
all-clear, and an all-clear carries no other topic.

The focus suggestion is there for variety — if something more important is going on elsewhere, \
follow that. Rather one thing thoroughly than everything superficially. Most rounds end silent, \
and that is good.""",
    "incident": """Your job now: events need a look. The live monitors flagged the events \
listed below. Find out with your tools what happened: the cause (logs, health checks, exit codes, \
out-of-memory, metrics), the impact (which service, who is affected) and whether it has resolved \
itself. Events with a common cause belong in one message. Then write a short explanation and — \
if needed — one concrete next step. For a false alarm, a harmless self-healing or a known state: \
stay silent, or use importance "info". "critical" only for a real outage of something important \
or a suspected break-in.""",
    "weekly": """Your job now: the look back on the week. It is Sunday evening. Look at the \
past week (the activity, the health report, updates, anything that stood out) and write a short \
review in 3–6 sentences of prose: what was notable (good or bad), a comparison where it helps, and \
— if useful — one recommendation. If the week was uneventful, one sentence is enough, or stay \
silent. Importance "info".""",
    "test": """Your job now: the user asked you to check now. Look at the server's current \
state and ALWAYS reply (decision "notify"): if something deserves attention, say what; if all is \
well, say so in one or two sentences with one concrete detail that shows you looked. Importance \
"info" unless something is genuinely wrong.""",
}

DECISION_TEXT = """
When you are done, end your reply with exactly one line of JSON and nothing after it:
{"decision": "notify" or "silent", "importance": "critical" or "important" or "info", \
"topic": "<short-topic-key like disk-root or nextcloud-down; the same key as an earlier message \
about the same thing>", "resolves": true or false, \
"title": "<at most 6 words>", "message": "<the message: one to three short sentences>", \
"detail": "<optional background, or empty>", "remember": "<optional note for your future \
self, or empty>"}
"""

DECISION_TOOLS = [
    {"name": "notify",
     "description": "Send the user a message and end this run.",
     "parameters": {"type": "object", "properties": {
         "text": {"type": "string", "description": "The finished message: one to three short "
                                                   "sentences of plain prose, no headings, no "
                                                   "emojis."},
         "detail": {"type": "string", "description": "Optional background the user can open: "
                                                     "numbers, the log line, the steps. Empty "
                                                     "when the message says it all."},
         "importance": {"type": "string", "enum": list(IMPORTANCE)},
         "topic": {"type": "string", "description": "Short topic key, e.g. disk-root, backup, "
                                                    "nextcloud-down. About something you wrote "
                                                    "before: the same key as then."},
         "resolves": {"type": "boolean", "description": "True only when the message is an "
                                                        "all-clear: something you reported "
                                                        "earlier is completely fine again."},
         "title": {"type": "string", "description": "At most 6 words."}},
         "required": ["text", "importance", "topic"]}},
    {"name": "stay_silent",
     "description": "Send nothing and end this run.",
     "parameters": {"type": "object", "properties": {
         "reason": {"type": "string", "description": "Short reason (internal, the user does not see it)."}},
         "required": ["reason"]}},
    {"name": "remember",
     "description": "Keep a short note for future runs (a baseline to compare against, "
                    "something the user said is intentional).",
     "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                    "required": ["text"]}},
]
READ_TOOLS = ["run_command", "read_file", "list_dir", "search_files"]


async def context_text(kind: str, incidents: list[dict]) -> str:
    """What the agent should not have to rediscover: a cheap picture of the
    server, what was already said, and what the user asked for."""
    from . import dockerapi, metrics, reports, sysinfo, updates
    parts: list[str] = [_time_line()]
    state = load_state()
    try:
        snap = await asyncio.to_thread(sysinfo.snapshot)
        parts.append(f"Now: CPU {snap['cpu_percent']}%, memory {snap['memory']['percent']}%, "
                     f"disk {snap['disk']['percent']}% ({snap['disk']['free'] // 10**9} GB free), "
                     f"load {snap['load'][0]:.2f} on {snap['cpu_count']} cores, "
                     f"up {int(snap['uptime'] // 86400)} days.")
    except Exception:
        pass
    try:
        from . import files
        drives = (await asyncio.to_thread(files.storage)).get("filesystems", [])
        shown = [f"{d['mount']} ({', '.join(x for x in (d.get('model') or d.get('label'), 'USB' if d.get('external') else '', d.get('fstype')) if x)}) "
                 f"{d['percent']:.0f}% full, {d['free'] // 10**9} GB free"
                 for d in drives if d.get("kind") != "boot"]
        if shown:
            parts.append("Drives: " + "; ".join(shown[:8]))
    except Exception:
        pass
    try:
        hist = metrics.history(60)
        pings = [p["ping"] for p in hist if "ping" in p]
        if pings:
            lost = sum(1 for p in pings if p is None)
            good = [p for p in pings if p is not None]
            parts.append(f"Internet, last hour: {lost} of {len(pings)} probes failed"
                         + (f", median latency {sorted(good)[len(good) // 2]:.0f} ms" if good else ""))
    except Exception:
        pass
    try:
        containers = await dockerapi.list_containers(all_=True)
        bad = [f"{c['name']} ({c['state']}{'/' + c['health'] if c['health'] else ''})"
               for c in containers if c["state"] != "running" or c["health"] == "unhealthy"]
        parts.append(f"Containers: {sum(c['state'] == 'running' for c in containers)}"
                     f"/{len(containers)} running" + (f"; not healthy: {', '.join(bad[:12])}" if bad else ""))
    except Exception:
        pass
    parts.extend(probes.context_lines(state, _clock))
    try:
        found = await updates.check_docker_updates()
        ups = [u for u in found if u["update_available"] and not u["ignored"]]
        if ups:
            parts.append("Image updates waiting (the app's Updates screen shows the same list): "
                         + "; ".join(_update_line(u) for u in ups[:15])
                         + ". \"security-sensitive\" describes the software, not the update.")
        held = [u["label"] for u in found if u.get("rebuild_pending") and not u["ignored"]]
        if held:
            parts.append(f"Not offered yet: {len(held)} rebuilt images with an unchanged version "
                         f"({', '.join(held[:8])}); the app offers them once the installed image "
                         f"is {updates.REBUILD_AFTER_DAYS} days old.")
    except Exception:
        pass
    try:
        parts.append(_packages_line(await updates.check_apt_updates()))
    except Exception:
        pass
    try:
        r = reports.latest_report()
        if r:
            issues = [f"{c['title']} [{c['status']}]: {c['summary'][:120]}" for c in r["checks"]
                      if c["status"] in ("warn", "crit") and not c.get("muted")]
            parts.append(f"Last health check ({_ago(r['time'])}): score {r.get('points', '?')}/100"
                         + ("; " + "; ".join(issues[:8]) if issues else ""))
    except Exception:
        pass
    recent = [e for e in list(activity.EVENTS)[-400:]
              if e["severity"] in ("warn", "crit") and time.time() - e["t"] < 6 * 3600]
    if recent and kind != "incident":
        parts.append("Warnings in the activity feed, last 6 hours: " + "; ".join(
            f"{_clock(e['t'])} {e['title']}" for e in recent[-12:]))
    if incidents:
        parts.append("EVENTS TO INVESTIGATE:\n" + "\n".join(
            f"- {_clock(e.get('t') or time.time())} [{e.get('severity')}] {e.get('title')}"
            + (f" — {e.get('detail')}" if e.get('detail') else "") for e in incidents[-20:]))
    sent = [m for m in state.get("sent", []) if time.time() - m["t"] < 7 * 86400][-12:]
    if sent:
        parts.append("What you told the user in the last 7 days. Do not repeat it without news; "
                     "about the same thing, use the same topic key:\n"
                     + "\n".join(f"- {_ago(m['t'])}: [{m.get('importance')}] topic "
                                 f"{m.get('topic')}: {m.get('text', '')[:160]}" for m in sent))
    s = settings()
    mutes = [m for m in s.get("mutes") or [] if m.get("until", 0) > time.time()]
    if mutes:
        parts.append("Topics the user muted (do not report): " + ", ".join(
            m["topic"] + (f" ({m['note']})" if m.get("note") else "") for m in mutes))
    unhelpful = [f["topic"] for f in state.get("feedback", [])[-20:] if not f.get("helpful")]
    if unhelpful:
        parts.append("The user found messages on these topics not helpful: "
                     + ", ".join(sorted(set(unhelpful))[:10]))
    memory = state.get("memory", [])[-15:]
    if memory:
        parts.append("Your notes from earlier runs:\n" + "\n".join(
            f"- {_day(m['t'])}: {m['text']}" for m in memory))
    if s.get("knowledge"):
        parts.append("What the user wants you to know about this server:\n" + s["knowledge"])
    return "\n\n".join(parts)


def _server_timezone() -> str:
    from . import hostrun
    for path in (hostrun.HOST + "/etc/timezone", "/etc/timezone"):
        try:
            with open(path) as fh:
                name = fh.read().strip()
            if name:
                return name
        except OSError:
            continue
    return time.tzname[0] or "UTC"


def _time_line() -> str:
    """The user's clock and the server's: logs speak UTC, the user does not."""
    s = settings()
    local = local_now(s)
    offset = local.strftime("%z")
    zone = (f"{s['timezone']}, UTC{offset[:3]}:{offset[3:]}" if s.get("timezone") and offset
            else "the server's time zone")
    return (f"It is {local.strftime('%A %d.%m. %H:%M')} for the user ({zone}). The server's clock "
            f"and log files run on {_server_timezone()}; the output of run_command is already in "
            f"the user's time.")


def _update_line(u: dict) -> str:
    version, new = u.get("version") or "", u.get("latest_version") or ""
    change = (f"rebuilt image, same version {version}" if u.get("rebuild")
              else f"{version} → {new}" if version and new and new != version
              else f"newer build of the {u.get('tag') or 'latest'} tag")
    bits = [change]
    if u.get("security"):
        bits.append("security-sensitive")
    if u.get("pending_since"):
        bits.append(f"waiting since {_day(u['pending_since'])}")
    if u.get("used_by"):
        bits.append("runs " + ", ".join(u["used_by"][:3]))
    return f"{u['label']} ({'; '.join(bits)})"


def _packages_line(apt: dict) -> str:
    if not apt.get("available"):
        return "Host packages: could not be read."
    pkgs = apt.get("packages") or []
    sec = [p["package"] for p in pkgs if p.get("security")]
    line = f"Host packages (apt on the host): {len(pkgs)} upgradable"
    if sec:
        line += f", {len(sec)} of them security updates ({', '.join(sec[:6])})"
    if apt.get("auto_security"):
        line += ("; unattended upgrades are on and install security updates by themselves every "
                 "morning" + (f", last run {_clock(apt['last_auto_run'])}"
                              if apt.get("last_auto_run") else ""))
    elif "auto_security" in apt:
        line += "; unattended upgrades are off"
    if apt.get("reboot_required"):
        line += "; the host waits for a reboot" + (
            f" ({', '.join(apt['reboot_packages'][:4])})" if apt.get("reboot_packages") else "")
    elif "reboot_required" in apt:
        line += "; no reboot pending"
    return line + "."


def _ago(t: float) -> str:
    minutes = int((time.time() - t) / 60)
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} days ago"


def _clock(t: float) -> str:
    return local_now(settings(), t).strftime("%a %H:%M")


def _day(t: float) -> str:
    return local_now(settings(), t).strftime("%d.%m.")


def _system_text() -> str:
    s = settings()
    language = LANGUAGES.get((s.get("lang") or "en")[:2].lower(), s.get("lang") or "English")
    return SYSTEM.format(language=f"Write in {language}",
                         timezone=s.get("timezone") or "the server's time zone")


def system_prompt(kind: str, engine: bool) -> str:
    text = _system_text() + "\n" + KIND_PROMPTS[kind]
    if engine:
        text += "\n" + DECISION_TEXT
    else:
        text += ("\n\nFinish with exactly one call of notify or stay_silent. Use remember for "
                 "notes worth keeping for later runs.")
    return text


# ------------------------------------------------------------------ decisions

_JSON_LINE = re.compile(r"\{[^{}]*\"decision\"[^{}]*\}\s*$", re.S)


def parse_decision(text: str) -> dict:
    """The JSON line an engine ends with; a reply without one is treated as a
    message only when it is clearly meant as one (test runs)."""
    match = _JSON_LINE.search((text or "").strip())
    if not match:
        return {"decision": "silent", "reason": "no decision line"}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {"decision": "silent", "reason": "unreadable decision line"}
    decision = "notify" if str(data.get("decision", "")).lower() == "notify" else "silent"
    importance = str(data.get("importance", "info")).lower()
    return {"decision": decision,
            "importance": importance if importance in IMPORTANCE else "info",
            "topic": str(data.get("topic") or "general")[:60],
            "resolves": str(data.get("resolves", "")).lower() in ("true", "1", "yes"),
            "title": str(data.get("title") or "")[:80],
            "text": str(data.get("message") or "").strip(),
            "detail": str(data.get("detail") or "").strip(),
            "remember": str(data.get("remember") or "")[:300]}


_CVE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)


def unverified_claims(text: str, sources: str) -> list[str]:
    """CVE numbers a message names that appear nowhere in what the watch was
    shown or read in this run — made up, like the "CVE-2026-12345 (auth bypass)"
    a small model once attached to a routine Synapse update."""
    known = {c.upper() for c in _CVE.findall(sources or "")}
    return sorted({c.upper() for c in _CVE.findall(text or "")} - known)


def _in_local_time(name: str, args: dict) -> dict:
    """A command the watch runs sees the user's time zone, so journalctl,
    systemctl and date print the times the user lives in instead of UTC."""
    tz = settings().get("timezone") or ""
    if name == "run_command" and re.fullmatch(r"[A-Za-z][A-Za-z0-9_+\-/]{1,40}", tz):
        return {**args, "command": f"export TZ={tz}; {args.get('command') or ''}"}
    return args


_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⌀-⏿]")


def clean_text(text: str) -> str:
    text = _EMOJI.sub("", text or "")
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def title_of(decision: dict) -> str:
    if decision.get("title"):
        return decision["title"]
    first = re.split(r"(?<=[.!?])\s", decision.get("text", ""), 1)[0]
    return (first[:77] + "…") if len(first) > 78 else first


async def _run_api(route: dict, kind: str, prompt: str, trace: list,
                   seen: list | None = None) -> tuple[dict, float]:
    """A run on an API provider or a local model: read-only tools plus the
    decision tools, like Hermes. Every tool output lands in `seen`, in full,
    for checking the message against it."""
    cfg = ai._cfg_for(route["provider"], route["model"])
    messages: list[dict] = [{"role": "user", "content": prompt}]
    usage = {"input": 0, "output": 0, "cache_read": 0}
    decision: dict | None = None
    sysprompt = system_prompt(kind, engine=False)
    final_text = ""
    looks = 0
    for step in range(MAX_STEPS):
        last = step == MAX_STEPS - 1
        if last and messages[-1]["role"] == "tool":
            # a careful model keeps looking; the round still has to end in a decision
            messages.append({"role": "user", "content": "That is enough looking. Decide now: "
                                                        "notify or stay_silent."})
        text_parts, calls, blocks = [], [], []
        async for what, payload in ai.get_stream(cfg, messages, sysprompt,
                                                 DECISION_TOOLS if last else READ_TOOLS + DECISION_TOOLS):
            if what == "text":
                text_parts.append(payload)
            elif what == "tool_call":
                calls.append(payload)
            elif what == "thinking_block":
                blocks.append(payload)
            elif what == "usage":
                usage["input"] += payload["input"]
                usage["output"] += payload["output"]
                usage["cache_read"] += payload.get("cache_read", 0)
        msg: dict = {"role": "assistant", "content": "".join(text_parts), "tool_calls": calls}
        if blocks:
            msg["thinking_blocks"] = blocks
        messages.append(msg)
        if "".join(text_parts).strip():
            final_text = "".join(text_parts)
        if not calls:
            if step < MAX_STEPS - 1:
                messages.append({"role": "user", "content": "Finish now with notify or stay_silent."})
                continue
            break
        for tc in calls:
            name, args = tc["name"], tc.get("args") or {}
            if name == "notify":
                decision = {"decision": "notify", "text": str(args.get("text", "")),
                            "detail": str(args.get("detail", "")),
                            "importance": args.get("importance", "info"),
                            "topic": str(args.get("topic") or "general")[:60],
                            "resolves": args.get("resolves") in (True, "true", "True"),
                            "title": str(args.get("title") or "")[:80]}
                out = "sent"
            elif name == "stay_silent":
                decision = {"decision": "silent", "reason": str(args.get("reason", ""))[:200]}
                out = "ok"
            elif name == "remember":
                _remember(str(args.get("text", "")))
                out = "noted"
            elif looks >= MAX_LOOKS:
                out = "[enough looking for this round: decide with what you have]"
            elif agents.sentinel_may_run(name, args):
                looks += 1
                t0 = time.time()
                out = await ai.execute_tool(name, _in_local_time(name, args), ai.DEFAULT_WORKDIR)
                trace.append({"tool": name, "detail": agents._args_summary(name, args),
                              "output": str(out)[:400], "ms": int((time.time() - t0) * 1000)})
                if seen is not None:
                    seen.append(str(out))
            else:
                out = agents.SENTINEL_BLOCKED
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": str(out)})
        if decision:
            break
    cost = ai.estimate_cost(cfg["provider"], cfg["model"], usage["input"], usage["output"],
                            usage["cache_read"]) or 0.0
    ai._persist_usage(cfg, {"input": usage["input"] + usage["cache_read"],
                            "output": usage["output"]}, cost)
    if not decision:
        decision = parse_decision(final_text) if final_text else {"decision": "silent",
                                                                  "reason": "no decision"}
    return decision, cost


async def _run_engine(route: dict, kind: str, prompt: str, trace: list,
                      seen: list | None = None) -> tuple[dict, float]:
    """A run on a subscription: the CLI investigates in plan mode (it may look,
    never change) and ends with the decision as a line of JSON."""
    result = await engines.run_headless(
        route["provider"], system_prompt(kind, engine=True) + "\n\n" + prompt,
        model=route.get("model", ""), mode="plan", timeout=900)
    trace.extend(result.get("steps", [])[:30])
    if seen is not None:
        seen.extend(str(step.get("output", "")) for step in result.get("steps", []))
    decision = parse_decision(result.get("text", ""))
    if decision.get("remember"):
        _remember(decision["remember"])
    return decision, 0.0


def _remember(text: str) -> None:
    text = (text or "").strip()
    if not text:
        return
    state = load_state()
    state.setdefault("memory", []).append({"t": time.time(), "text": text[:300]})
    save_state(state)


# ------------------------------------------------------------------ delivery

def actions_for(text: str, topic: str) -> list[dict]:
    """Links from a message into the app: the container it names, updates,
    storage, health, the assistant."""
    out: list[dict] = []
    hay = f"{topic} {text}".lower()
    try:
        names = [e["target"] for e in list(activity.EVENTS)[-300:]
                 if e["category"] == "containers" and e.get("target")]
    except Exception:
        names = []
    seen = set()
    for name in sorted(set(names), key=len, reverse=True):
        if len(name) > 2 and name.lower() in hay and name not in seen:
            out.append({"kind": "container", "label": f"Open {name}", "target": name})
            seen.add(name)
        if len(out) >= 2:
            break
    if any(w in hay for w in ("update", "image", "version")):
        out.append({"kind": "open", "label": "Updates", "target": "updates"})
    if any(w in hay for w in ("disk", "storage", "space", "full")):
        out.append({"kind": "open", "label": "Storage", "target": "storage"})
    if any(w in hay for w in ("backup",)):
        out.append({"kind": "open", "label": "Health", "target": "checks"})
    if any(w in hay for w in ("login", "ssh", "sudo", "banned", "attack")):
        out.append({"kind": "open", "label": "Activity", "target": "activity"})
    out.append({"kind": "assistant", "label": "Ask the assistant",
                "prompt": f"The watch wrote: \"{text[:600]}\" — look into it and tell me what to do."})
    return out[:4]


async def deliver(decision: dict, kind: str, trace: list, state: dict, s: dict) -> dict:
    text = clean_text(decision.get("text", ""))
    detail = clean_text(decision.get("detail", ""))
    if detail and detail.strip() == text.strip():
        detail = ""
    importance = decision.get("importance", "info")
    topic = decision.get("topic", "general")
    title = title_of({**decision, "text": text})
    actions = actions_for(text + " " + detail, topic)
    body = text + (f"\n\n{detail}" if detail else "")
    notif = agents.add_notification("watch", STATUS_OF.get(importance, "info"), title, body,
                                    steps=trace)
    notif.pop("_repeat", None)
    agents.annotate_notification(notif["id"], kind="watch", importance=importance, topic=topic,
                                 run=kind, actions=actions)
    msg = channel.add("watch", text, detail=detail, title=title, importance=importance,
                      topic=topic, kind=kind, actions=actions, notification=notif["id"],
                      steps=_steps_for_channel(trace))
    state.setdefault("sent", []).append({"t": time.time(), "importance": importance,
                                         "topic": topic, "text": text[:300], "id": notif["id"],
                                         "message": msg["id"],
                                         "resolves": bool(decision.get("resolves"))})
    activity.push("app", "watch.message", "Watch: " + title, detail=text[:300],
                  severity={"critical": "crit", "important": "warn"}.get(importance, "info"),
                  source="watch")
    push.notify(title, text, kind="watch", importance=importance, thread="watch",
                data={"message": msg["id"]})
    if RANK.get(importance, 0) >= RANK.get(s.get("push_min", "important"), 1):
        await push_external(s, title, body, importance)
    return notif


async def push_external(s: dict, title: str, text: str, importance: str) -> list[str]:
    """ntfy and Matrix, best effort. Returns where it went."""
    sent = []
    name = config.get_server_name() or "PocketADM"
    ntfy = s.get("ntfy_url") or config.get_ntfy_url()
    if ntfy:
        await agents._push_ntfy(ntfy, STATUS_OF.get(importance, "info"), f"{name}: {title}", text)
        sent.append("ntfy")
    if s.get("matrix_homeserver") and s.get("matrix_room") and s.get("matrix_token"):
        if await send_matrix(s["matrix_homeserver"], s["matrix_room"], s["matrix_token"],
                             f"{text}" if importance == "info" else f"{title}\n\n{text}"):
            sent.append("matrix")
    return sent


async def send_matrix(homeserver: str, room: str, token: str, text: str) -> bool:
    """One message into a Matrix room (Element shows it like any chat)."""
    url = (homeserver.rstrip("/") + "/_matrix/client/v3/rooms/" + _quote(room)
           + "/send/m.room.message/" + secrets.token_hex(8))
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.put(url, json={"msgtype": "m.text", "body": text},
                                 headers={"Authorization": f"Bearer {token}"})
            return r.status_code < 300
    except Exception:
        return False


def _quote(room: str) -> str:
    from urllib.parse import quote
    return quote(room, safe="")


# ------------------------------------------------------------------ runs

async def run(kind: str = "observe", incidents: list[dict] | None = None,
              force: bool = False) -> dict:
    """One look at the server. Returns what happened (for the app and tests)."""
    global _running
    if _running and not force:
        return {"decision": "busy"}
    s = settings()
    state = load_state()
    route = config.get_ai_route("watch")
    record = {"t": time.time(), "kind": kind, "provider": route.get("provider", ""),
              "model": route.get("model", "")}
    if not route.get("provider") or not accounts.usable(route["provider"]):
        record.update(decision="error", error="No AI is connected for the watch.")
        state.setdefault("runs", []).append(record)
        save_state(state)
        return record
    left = budget_left(s, state)
    if left is not None and left <= 0 and kind not in ("test",):
        record.update(decision="skipped", reason="budget used up")
        state.setdefault("runs", []).append(record)
        save_state(state)
        return record
    _running = True
    trace: list = []
    seen: list = []
    prompt = ""
    try:
        lens = LENSES[int(time.time() // 3600) % len(LENSES)]
        prompt = (f"{'Round' if kind == 'observe' else kind.capitalize()} at "
                  f"{local_now(s).strftime('%A %d.%m. %H:%M')}."
                  + (f" Focus suggestion: {lens}." if kind == "observe" else "")
                  + "\n\nWhat PocketADM already knows:\n" + await context_text(kind, incidents or []))
        engine = route["provider"] in engines.ENGINES
        runner = _run_engine if engine else _run_api
        decision, cost = await asyncio.wait_for(runner(route, kind, prompt, trace, seen=seen), 1200)
    except Exception as e:  # noqa: BLE001 — recorded and shown on the watch screen
        record.update(decision="error", error=f"{type(e).__name__}: {str(e)[:300]}")
        state = load_state()
        state.setdefault("runs", []).append(record)
        save_state(state)
        return record
    finally:
        _running = False
    state = load_state()
    state.setdefault("ledger", []).append({"t": time.time(), "cost": cost, "kind": kind})
    record["cost"] = cost
    if kind == "test" and decision.get("decision") != "notify" and decision.get("text"):
        decision["decision"] = "notify"
    if decision.get("decision") == "notify" and decision.get("text"):
        importance = decision.get("importance", "info")
        invented = unverified_claims(decision.get("text", "") + " " + decision.get("detail", ""),
                                     prompt + "\n" + "\n".join(seen))
        if invented:
            allowed, why = False, "unverified " + ", ".join(invented[:3])
        elif kind == "test":
            allowed, why = True, ""
        else:
            allowed, why = may_send(s, state, importance, decision.get("topic", ""), kind=kind,
                                    resolves=bool(decision.get("resolves")))
        if allowed:
            notif = await deliver(decision, kind, trace, state, s)
            record.update(decision="notify", importance=importance,
                          topic=decision.get("topic"), notification=notif["id"])
            audit.record("watch_message", target=decision.get("topic", ""), source="watch",
                         detail=title_of(decision), status=STATUS_OF.get(importance, "info"))
            # an outage the user was told about gets its all-clear once the site answers
            for event in incidents or []:
                site = (state.get("sites") or {}).get(event.get("target") or "")
                if event.get("kind") == "site.down" and site and site.get("down_since"):
                    site["announced"] = True
        else:
            record.update(decision="held", reason=why, topic=decision.get("topic"),
                          importance=importance)
            state.setdefault("held", []).append({"t": time.time(), **{k: decision.get(k) for k in
                                                                      ("importance", "topic", "text", "title")}})
            state["held"] = state["held"][-20:]
    else:
        record.update(decision="silent", reason=decision.get("reason", ""))
    state.setdefault("runs", []).append(record)
    save_state(state)
    return record


# ------------------------------------------------------------------ the channel: answering

CHAT_PROMPT = """Your job now: the user wrote to you in your channel. Answer exactly what they asked, \
directly — one to five short sentences in the same plain style; a list only when they ask for one. \
Give the concrete numbers they asked for (from the context below or your tools). When the answer \
needs facts from the server, look first with your read-only tools; never guess, and never say \
something is missing or not running unless a tool showed it — if a check came back empty, say what \
you checked. \
When they ask you to be quieter, to stop reporting something or to pause, do it with mute_topic, \
unmute_topic or pause_watch and confirm in one sentence. When they ask you to change something on \
the server, you cannot: name the step and say that the assistant (PocketADM's agent, which asks \
before every change) can do it. When they tell you something to keep in mind ("Minecraft is \
stopped on purpose"), use remember and say that you will."""

CHAT_TOOLS = [
    {"name": "mute_topic",
     "description": "Stop messages about a topic for a while.",
     "parameters": {"type": "object", "properties": {
         "topic": {"type": "string", "description": "The topic key or a word in it, e.g. backup, "
                                                    "disk-root, nextcloud"},
         "days": {"type": "number", "description": "How long, in days. Default 7."},
         "note": {"type": "string", "description": "Why, in a few words."}},
         "required": ["topic"]}},
    {"name": "unmute_topic",
     "description": "Report a muted topic again.",
     "parameters": {"type": "object", "properties": {"topic": {"type": "string"}},
                    "required": ["topic"]}},
    {"name": "pause_watch",
     "description": "Pause all messages except critical ones for some hours; 0 resumes.",
     "parameters": {"type": "object", "properties": {"hours": {"type": "number"}},
                    "required": ["hours"]}},
    DECISION_TOOLS[2],          # remember
]

ENGINE_CHAT_TEXT = """
Write your answer as plain text. To also mute a topic, pause yourself or keep a note, end with \
exactly one line of JSON and nothing after it, for example {"mute": "backup", "days": 7} or \
{"unmute": "backup"} or {"pause_hours": 8} or {"remember": "Minecraft is stopped on purpose"}.
"""

_ACTION_LINE = re.compile(r"\n?\s*(\{[^{}]*\"(?:mute|unmute|pause_hours|remember)\"[^{}]*\})\s*$")


def _chat_action(name: str, args: dict) -> str:
    """The few things the user may ask the watch itself to do — all about the
    watch, none about the server."""
    if name == "mute_topic":
        topic = str(args.get("topic") or "").strip()
        if not topic:
            return "no topic given"
        days = float(args.get("days") or 7)
        mute(topic, max(1.0, min(days, 90.0)) * 24, str(args.get("note") or "asked in the channel"))
        return f"muted '{topic}' for {days:g} days"
    if name == "unmute_topic":
        mute(str(args.get("topic") or ""), 0)
        return "unmuted"
    if name == "pause_watch":
        hours = max(0.0, min(float(args.get("hours") or 0), 24 * 14))
        pause(int(hours * 60))
        return f"paused for {hours:g} hours" if hours else "resumed"
    if name == "remember":
        _remember(str(args.get("text", "")))
        return "noted"
    return "unknown"


def _conversation_text(limit: int = 16) -> str:
    lines = []
    for m in channel.conversation(limit):
        who = "You" if m["role"] == "watch" else "User"
        line = f"{who} ({_clock(m['t'])}): {m['text']}"
        if m.get("detail"):
            line += f"\n   [detail you gave: {m['detail'][:500]}]"
        lines.append(line)
    return "\n".join(lines)


async def _chat_api(route: dict, prompt: str, trace: list) -> tuple[str, float]:
    cfg = ai._cfg_for(route["provider"], route["model"])
    sysprompt = _system_text() + "\n" + CHAT_PROMPT
    messages: list[dict] = [{"role": "user", "content": prompt}]
    usage = {"input": 0, "output": 0, "cache_read": 0}
    tools = READ_TOOLS + CHAT_TOOLS
    answer = ""
    for _ in range(MAX_STEPS):
        text_parts, calls, blocks = [], [], []
        async for what, payload in ai.get_stream(cfg, messages, sysprompt, tools):
            if what == "text":
                text_parts.append(payload)
            elif what == "tool_call":
                calls.append(payload)
            elif what == "thinking_block":
                blocks.append(payload)
            elif what == "usage":
                usage["input"] += payload["input"]
                usage["output"] += payload["output"]
                usage["cache_read"] += payload.get("cache_read", 0)
        msg: dict = {"role": "assistant", "content": "".join(text_parts), "tool_calls": calls}
        if blocks:
            msg["thinking_blocks"] = blocks
        messages.append(msg)
        if "".join(text_parts).strip():
            answer = "".join(text_parts)
        if not calls:
            break
        for tc in calls:
            name, args = tc["name"], tc.get("args") or {}
            if name in ("mute_topic", "unmute_topic", "pause_watch", "remember"):
                out = _chat_action(name, args)
                trace.append({"tool": name, "detail": agents._args_summary(name, args), "output": out})
            elif agents.sentinel_may_run(name, args):
                t0 = time.time()
                out = await ai.execute_tool(name, _in_local_time(name, args), ai.DEFAULT_WORKDIR)
                trace.append({"tool": name, "detail": agents._args_summary(name, args),
                              "output": str(out)[:400], "ms": int((time.time() - t0) * 1000)})
            else:
                out = agents.SENTINEL_BLOCKED
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": str(out)})
    cost = ai.estimate_cost(cfg["provider"], cfg["model"], usage["input"], usage["output"],
                            usage["cache_read"]) or 0.0
    ai._persist_usage(cfg, {"input": usage["input"] + usage["cache_read"],
                            "output": usage["output"]}, cost)
    return answer, cost


async def _chat_engine(route: dict, prompt: str, trace: list) -> tuple[str, float]:
    result = await engines.run_headless(
        route["provider"],
        _system_text() + "\n" + CHAT_PROMPT + "\n" + ENGINE_CHAT_TEXT
        + "\n\n" + prompt, model=route.get("model", ""), mode="plan", timeout=600)
    trace.extend(result.get("steps", [])[:30])
    text = result.get("text", "")
    match = _ACTION_LINE.search(text)
    if match:
        text = text[:match.start()].rstrip()
        try:
            data = json.loads(match.group(1))
        except ValueError:
            data = {}
        if data.get("mute"):
            _chat_action("mute_topic", {"topic": data["mute"], "days": data.get("days", 7)})
        if data.get("unmute"):
            _chat_action("unmute_topic", {"topic": data["unmute"]})
        if "pause_hours" in data:
            _chat_action("pause_watch", {"hours": data.get("pause_hours") or 0})
        if data.get("remember"):
            _chat_action("remember", {"text": data["remember"]})
    return text, 0.0


async def answer() -> dict | None:
    """Reply to what the user wrote in the channel since the watch last spoke.
    One answer at a time; a question sent meanwhile is answered right after."""
    if channel.replying:
        return None
    pending = channel.unanswered()
    if not pending:
        return None
    route = config.get_ai_route("watch")
    if not route.get("provider") or not accounts.usable(route["provider"]):
        return channel.add("system", "No AI is connected for the watch yet. Choose one in its "
                                     "settings, then ask again.", kind="chat")
    s = settings()
    state = load_state()
    left = budget_left(s, state)
    if left is not None and left <= 0:
        return channel.add("system", "The watch has used up this month's budget. Raise it in the "
                                     "watch settings to keep chatting.", kind="chat")
    started = time.time()
    channel.replying.update(since=started, to=pending[-1]["id"])
    trace: list = []
    try:
        latest = "\n".join(m["text"] for m in pending)
        # the conversation first, the current facts after it: they are newer
        # than anything said in the channel, and an answer that contradicts
        # them (even one of your own from earlier) has to be corrected
        prompt = (f"It is {local_now(s).strftime('%A %d.%m. %H:%M')}.\n\n"
                  "Your channel with the user so far (oldest first):\n" + _conversation_text()
                  + "\n\nThe server right now (newer than everything above — where it contradicts "
                    "something said earlier, including by you, these facts win and you correct "
                    "yourself):\n" + await context_text("chat", [])
                  + f"\n\nAnswer the user's latest message:\n{latest}")
        engine = route["provider"] in engines.ENGINES
        runner = _chat_engine if engine else _chat_api
        text, cost = await asyncio.wait_for(runner(route, prompt, trace), 900)
    except Exception as e:  # noqa: BLE001 — shown in the channel instead of a silent failure
        channel.replying.clear()
        return channel.add("system", f"The watch could not answer ({type(e).__name__}: "
                                     f"{str(e)[:200]}).", kind="chat")
    state = load_state()
    state.setdefault("ledger", []).append({"t": time.time(), "cost": cost, "kind": "chat"})
    state.setdefault("runs", []).append({"t": started, "kind": "chat", "decision": "reply",
                                         "provider": route.get("provider", ""),
                                         "model": route.get("model", ""), "cost": cost})
    save_state(state)
    text = clean_text(text) or "I could not put an answer together — ask me again?"
    links = [a for a in actions_for(text, "") if a["kind"] != "assistant"
             or re.search(r"assist", text, re.I)]
    msg = channel.add("watch", text, kind="chat", reply_to=pending[-1]["id"], actions=links,
                      steps=_steps_for_channel(trace))
    channel.replying.clear()
    push.notify("Watch", text, kind="watch", importance="info", thread="watch",
                data={"message": msg["id"]})
    if any(m["role"] == "user" and m["t"] > started for m in channel.conversation(40)):
        asyncio.ensure_future(answer())
    return msg


def _steps_for_channel(trace: list) -> list[dict]:
    """What the watch looked at, for "What it checked" under a message."""
    out = []
    for step in trace[:12]:
        out.append({"tool": str(step.get("tool", ""))[:40],
                    "detail": str(step.get("detail", ""))[:200],
                    "output": str(step.get("output", ""))[:300]})
    return out


def welcome() -> dict | None:
    """The first line in a fresh channel, so it never opens empty and says what
    it is for."""
    if channel.conversation(1):
        return None
    lang = (settings().get("lang") or "en")[:2].lower()
    text = WELCOME.get(lang, WELCOME["en"])
    return channel.add("watch", text, kind="system", title="The watch is on")


WELCOME = {
    "en": "I am keeping an eye on this server now. I write when something is worth knowing — "
          "usually rarely, and only critical things at night. Ask me anything here, or tell me "
          "what to leave alone.",
    "de": "Ich behalte diesen Server ab jetzt im Blick. Ich melde mich, wenn etwas wichtig ist — "
          "meistens selten, nachts nur bei Kritischem. Frag mich hier alles, oder sag mir, was ich "
          "in Ruhe lassen soll.",
}


# ------------------------------------------------------------------ scheduler

def _week_key(dt: datetime) -> str:
    year, week, _ = dt.isocalendar()
    return f"{year}-W{week:02d}"


async def tick(now: float | None = None) -> str | None:
    """One scheduler step: run what is due. Returns the kind it ran."""
    from . import sysinfo
    now = now or time.time()
    s = settings()
    if not s["enabled"] or config.DEMO:
        return None
    state = load_state()
    try:
        snap = await asyncio.to_thread(sysinfo.snapshot)
        for event in threshold_events(snap):
            key = event["kind"]
            last = state.get("thresholds", {}).get(key, 0)
            if now - last > 6 * 3600:          # a full disk is news once, not every minute
                state.setdefault("thresholds", {})[key] = now
                state.setdefault("incidents", []).append({**event, "t": now})
                state.setdefault("first_incident_at", now)
        save_state(state)
    except Exception:
        pass
    await _look_at_sites(state, now, s)
    state = load_state()
    incidents = state.get("incidents") or []
    if incidents and now - state.get("first_incident_at", now) >= DEBOUNCE:
        state["incidents"], state["first_incident_at"] = [], 0
        seen = state.setdefault("investigated", {})
        for e in incidents:
            seen[_incident_key(e)] = now
        state["investigated"] = {k: v for k, v in seen.items() if now - v < 86400}
        save_state(state)
        await run("incident", incidents)
        return "incident"
    if s.get("paused_until", 0) > now:
        return None
    local = local_now(s, now)
    if s.get("weekly") and local.weekday() == 6 and local.hour * 60 + local.minute >= 18 * 60 + 30 \
            and state.get("last_weekly") != _week_key(local):
        state["last_weekly"] = _week_key(local)
        save_state(state)
        await run("weekly")
        return "weekly"
    interval = s.get("interval_min", 0)
    if interval and now - state.get("last_round", 0) >= interval * 60 and not in_quiet_hours(s, now):
        left = budget_left(s, state, now)
        # spend evenly: a round is skipped while the month's spending runs ahead
        if left is not None and s["budget_usd"]:
            pace = spent(state, 30, now) / s["budget_usd"]
            if pace > 0.9:
                return None
        state["last_round"] = now
        save_state(state)
        await run("observe")
        return "observe"
    return None


async def _look_at_sites(state: dict, now: float, s: dict) -> None:
    """The site checks (probes.py), when they are due: record what changed, and
    send the all-clear for an outage the user was told about."""
    try:
        looked = await probes.tick(state, now)
    except Exception:
        return
    save_state(state)
    # recorded only now: a warning goes to note_event, which writes the same file
    for e in looked["events"]:
        activity.push(e["category"], e["kind"], e["title"], detail=e.get("detail", ""),
                      severity=e["severity"], target=e.get("target", ""), source="probe")
    if looked["back"] and s.get("paused_until", 0) <= now:
        state = load_state()
        await deliver(all_clear(looked["back"], s), "resolved", [], state, s)
        save_state(state)


ALL_CLEAR = {
    "de": {"one": "{sites} ist wieder erreichbar", "many": "{sites} sind wieder erreichbar",
           "lasted": "der Ausfall dauerte {lasted} (seit {since} Uhr)", "and": "und",
           "more": "{n} weitere", "title": "Wieder erreichbar",
           "minutes": ("Minute", "Minuten"), "hours": ("Stunde", "Stunden")},
    "en": {"one": "{sites} is reachable again", "many": "{sites} are reachable again",
           "lasted": "it was down for {lasted} (since {since})", "and": "and",
           "more": "{n} more", "title": "Reachable again",
           "minutes": ("minute", "minutes"), "hours": ("hour", "hours")},
}


def _duration(seconds: float, words: dict) -> str:
    minutes = max(1, round(seconds / 60))
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{minutes} {words['minutes'][minutes != 1]}"
    return f"{hours} {words['hours'][hours != 1]}" + (
        f" {rest} {words['minutes'][rest != 1]}" if rest else "")


def all_clear(back: list[dict], s: dict) -> dict:
    """The message that closes an outage: written here, not by the model — it
    only has to say which sites answer again and how long they were gone."""
    words = ALL_CLEAR.get((s.get("lang") or "en")[:2].lower(), ALL_CLEAR["en"])
    hosts = [b["host"] for b in back]
    if len(hosts) == 1:
        names = hosts[0]
    elif len(hosts) <= 3:
        names = f"{', '.join(hosts[:-1])} {words['and']} {hosts[-1]}"
    else:
        names = f"{', '.join(hosts[:2])} {words['and']} {words['more'].format(n=len(hosts) - 2)}"
    since = local_now(s, min(b["since"] for b in back)).strftime("%H:%M")
    text = ((words["one"] if len(hosts) == 1 else words["many"]).format(sites=names) + " – "
            + words["lasted"].format(lasted=_duration(max(b["lasted"] for b in back), words),
                                     since=since) + ".")
    return {"text": text, "title": words["title"], "importance": "info", "topic": "sites-back",
            "resolves": True}


async def _scheduler() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            await tick()
        except Exception:
            pass
        await asyncio.sleep(60)


def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.ensure_future(_scheduler())


# ------------------------------------------------------------------ status for the app

def status() -> dict:
    s = settings()
    state = load_state()
    route = config.get_ai_route("watch")
    now = time.time()
    interval = s.get("interval_min", 0)
    next_round = (state.get("last_round", 0) + interval * 60) if interval else None
    runs = list(reversed(state.get("runs", [])))[:15]
    return {
        "settings": public_settings(),
        "route": {"provider": route.get("provider", ""), "model": route.get("model", ""),
                  "label": accounts.provider_label(route.get("provider", "")),
                  "usable": accounts.usable(route.get("provider", ""))},
        "running": _running,
        "paused": s.get("paused_until", 0) > now,
        "quiet_now": in_quiet_hours(s, now),
        "last_round": state.get("last_round") or None,
        "next_round": max(next_round, now) if next_round else None,
        "sent_today": {i: sent_today(state, s, i, now) for i in IMPORTANCE},
        "spent_30d": spent(state, 30, now),
        "budget_left": budget_left(s, state, now),
        "pending_events": len(state.get("incidents") or []),
        "runs": runs,
        "held": list(reversed(state.get("held", [])))[:5],
        "memory": [m["text"] for m in state.get("memory", [])[-10:]],
    }


def pause(minutes: int) -> dict:
    s = settings()
    s["paused_until"] = time.time() + max(0, minutes) * 60 if minutes else 0
    config.settings["watch"] = s
    config.save_settings(config.settings)
    return status()


def mute(topic: str, hours: float, note: str = "") -> dict:
    s = settings()
    topic = (topic or "").strip()[:60]
    mutes = [m for m in s.get("mutes") or [] if m.get("topic") != topic and m.get("until", 0) > time.time()]
    if hours > 0 and topic:
        mutes.append({"topic": topic, "until": time.time() + hours * 3600, "note": note[:120]})
    s["mutes"] = mutes
    config.settings["watch"] = s
    config.save_settings(config.settings)
    return status()


def feedback(notification_id: str, helpful: bool, topic: str = "") -> None:
    state = load_state()
    topic = topic or next((m.get("topic") for m in state.get("sent", [])
                           if m.get("id") == notification_id or m.get("message") == notification_id), "")
    state.setdefault("feedback", []).append({"t": time.time(), "id": notification_id,
                                             "topic": topic, "helpful": bool(helpful)})
    save_state(state)
    agents.annotate_notification(notification_id, feedback="helpful" if helpful else "not_helpful")


def forget_memory() -> dict:
    state = load_state()
    state["memory"] = []
    save_state(state)
    return status()
