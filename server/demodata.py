"""Sample data for demo mode — a believable little homeserver.

Used by dockerapi when HELMSMAN_DEMO is set and no Docker socket is mounted,
so a public demo instance can show the full UI without touching a real host.
"""
import random
import time

from . import config, store, tasks

_NOW = time.time()

CONTAINERS = [
    # name, image, state, ports, project, service, hours_up, health
    ("nextcloud",        "nextcloud:29-apache",                "running", [(80, 8081)],  "cloud", "nextcloud", 720, "healthy"),
    ("nextcloud-db",     "mariadb:11",                         "running", [],            "cloud", "db",        720, ""),
    ("nextcloud-redis",  "redis:7-alpine",                     "running", [],            "cloud", "redis",     720, ""),
    ("jellyfin",         "jellyfin/jellyfin:latest",           "running", [(8096, 8096)],"media", "jellyfin",  312, ""),
    ("navidrome",        "deluan/navidrome:latest",            "running", [(4533, 4533)],"media", "navidrome", 312, ""),
    ("vaultwarden",      "vaultwarden/server:latest",          "running", [(80, 8222)],  "vault", "vaultwarden", 96, "healthy"),
    ("pihole",           "pihole/pihole:latest",               "running", [(53, 53), (80, 8053)], "dns", "pihole", 1400, "healthy"),
    ("grafana",          "grafana/grafana:11.1.0",             "running", [(3000, 3000)],"monitoring", "grafana", 96, ""),
    ("prometheus",       "prom/prometheus:latest",             "running", [(9090, 9090)],"monitoring", "prometheus", 96, ""),
    ("uptime-kuma",      "louislam/uptime-kuma:1",             "running", [(3001, 3001)],"monitoring", "uptime-kuma", 96, "healthy"),
    ("gitea",            "gitea/gitea:1.22",                   "running", [(3000, 3002), (22, 2222)], "git", "server", 480, ""),
    ("helmsman",         "ghcr.io/maxaufknax/helmsman:latest", "running", [(8080, 8090)],"helmsman", "helmsman", 24, ""),
    ("speedtest-tracker", "lscr.io/linuxserver/speedtest-tracker:latest", "exited", [], "speedtest", "speedtest-tracker", 0, ""),
]

_LOG_LINES = [
    "INFO  ready — listening on 0.0.0.0",
    "INFO  request completed in 12ms",
    "INFO  scheduled task finished ok",
    "WARN  slow query took 1.2s",
    "INFO  health check passed",
    "INFO  cache hit ratio 94%",
]


def list_containers(all_: bool = True) -> list[dict]:
    out = []
    for i, (name, image, state, ports, project, service, hours, health) in enumerate(CONTAINERS):
        if not all_ and state != "running":
            continue
        out.append({
            "id": f"{i:012x}"[:12],
            "name": name,
            "image": image,
            "state": state,
            "status": (f"Up {hours // 24} days" if hours >= 48 else f"Up {hours} hours")
                      + (f" ({health})" if health else "") if state == "running"
                      else "Exited (1) 2 hours ago",
            "health": health,
            "ports": [{"private": pr, "public": pu, "type": "tcp", "ip": "0.0.0.0"}
                      for pr, pu in ports],
            "compose_project": project,
            "compose_service": service,
            "created": int(_NOW - hours * 3600),
            "mounts_docker_sock": name == "helmsman",
        })
    return sorted(out, key=lambda x: (x["state"] != "running", x["name"]))


def _by_id(cid: str) -> dict | None:
    return next((c for c in list_containers()
                 if c["id"].startswith(cid) or c["name"] == cid), None)


def inspect_container(cid: str) -> dict:
    c = _by_id(cid) or list_containers()[0]
    return {"Id": c["id"] * 5, "Name": "/" + c["name"],
            "Config": {"Image": c["image"], "Env": [], "Labels": {
                "com.docker.compose.project": c["compose_project"],
                "com.docker.compose.service": c["compose_service"]}},
            "State": {"Status": c["state"], "StartedAt": "2026-07-01T00:00:00Z",
                      "Health": {"Status": c["health"]} if c["health"] else None},
            "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
            "RestartCount": 0, "Created": "2026-06-01T00:00:00Z",
            "Mounts": [], "NetworkSettings": {"Networks": {"bridge": {}}}}


def container_detail(cid: str) -> dict:
    c = _by_id(cid) or list_containers()[0]
    env = ["TZ=Europe/Berlin", "PUID=1000", "PGID=1000",
           f"{c['compose_service'].upper()}_PASSWORD=never-shown"]
    from . import dockerapi  # noqa: E402 — masking lives with the real data
    healthy = c["health"] == "healthy"
    return {"id": c["id"], "name": c["name"], "image": c["image"], "image_id": "d" * 12,
            "created": "2026-06-01T00:00:00Z", "started_at": "2026-07-01T00:00:00Z",
            "finished_at": "", "state": c["state"], "exit_code": 0, "oom_killed": False,
            "error": "", "health": c["health"], "health_failing_streak": 0,
            "health_log": [{"start": "2026-07-11T09:00:00", "end": "2026-07-11T09:00:01",
                            "exit_code": 0, "output": "ok"}] if healthy else [],
            "restart_count": 0, "restart_policy": "unless-stopped", "restart_max": 0,
            "privileged": False, "env_count": len(env), "env": dockerapi.mask_env(env),
            "cmd": "", "entrypoint": "/init", "working_dir": "/app", "user": "",
            "hostname": c["name"],
            "mounts": [{"source": f"/srv/{c['compose_project']}/data", "dest": "/data",
                        "rw": True, "type": "bind", "name": ""}],
            "networks": [c["compose_project"] + "_default"],
            "network_details": [{"name": c["compose_project"] + "_default",
                                 "ip": "172.18.0." + str(int(c["id"], 16) % 200 + 2),
                                 "gateway": "172.18.0.1", "aliases": [c["compose_service"]]}],
            "network_mode": "bridge",
            "ports": [{"private": p["private"], "proto": "tcp", "public": p["public"],
                       "ip": p["ip"]} for p in c["ports"]],
            "resources": {"memory_limit": 0, "cpus": 0, "cpu_shares": 0, "pids_limit": 0},
            "log_driver": "json-file",
            "compose_dir": f"/srv/{c['compose_project']}",
            "compose_files": f"/srv/{c['compose_project']}/docker-compose.yml",
            "labels": {"com.docker.compose.project": c["compose_project"],
                       "com.docker.compose.service": c["compose_service"]}}


def container_top(cid: str) -> dict:
    c = _by_id(cid) or list_containers()[0]
    if c["state"] != "running":
        return {"titles": [], "processes": [], "note": "The container is not running."}
    rng = random.Random(cid)
    procs = [["1", "root", "0.0", "0.1", "12-03:11:09", "/init"],
             [str(rng.randint(80, 200)), "abc", f"{rng.uniform(0.2, 6):.1f}",
              f"{rng.uniform(1, 9):.1f}", "12-03:10:58", c["compose_service"] + " --serve"]]
    return {"titles": ["PID", "USER", "%CPU", "%MEM", "ELAPSED", "COMMAND"], "processes": procs}


def container_events(cid: str) -> list[dict]:
    base = _NOW
    return [
        {"t": base - 3600 * 5, "action": "start", "summary": "started", "severity": "ok"},
        {"t": base - 3600 * 5 - 40, "action": "die", "summary": "exited (exit code 0)",
         "severity": "ok"},
        {"t": base - 86400 * 2, "action": "create", "summary": "was created", "severity": "ok"},
    ]


async def follow_logs(cid: str):
    import asyncio
    rng = random.Random(cid)
    for i in range(30):
        await asyncio.sleep(2)
        yield f"2026-07-11T10:{i:02d}:00Z {rng.choice(_LOG_LINES)}\n"


def container_logs(cid: str, tail: int = 200) -> str:
    rng = random.Random(cid)
    lines = [f"2026-07-11T0{i % 10}:00:00Z {rng.choice(_LOG_LINES)}"
             for i in range(min(tail, 40))]
    return "\n".join(lines) + "\n"


def container_stats(cid: str) -> dict:
    rng = random.Random(cid + str(int(time.time() // 3)))
    return {"cpu_percent": round(rng.uniform(0.1, 8.0), 1), "cpu_known": True,
            "mem_usage": rng.randint(40, 900) * 1024 * 1024,
            "mem_limit": 8 * 1024 ** 3,
            "net_rx": rng.randint(10, 900) * 1024 ** 2, "net_tx": rng.randint(5, 300) * 1024 ** 2,
            "blk_read": rng.randint(1, 900) * 1024 ** 2, "blk_write": rng.randint(1, 400) * 1024 ** 2,
            "pids": rng.randint(4, 40),
            "net_rx_rate": rng.uniform(200, 40000), "net_tx_rate": rng.uniform(100, 9000)}


def inspect_image(name: str) -> dict:
    # a fake local digest that never matches the registry -> demo shows updates
    return {"Id": "sha256:" + "d" * 64, "Created": "2026-03-01T00:00:00.0Z",
            "RepoDigests": [name.split("@")[0].rsplit(":", 1)[0] + "@sha256:" + "0" * 64]}


def engine_info() -> dict:
    cs = list_containers()
    return {"containers": len(cs), "running": sum(c["state"] == "running" for c in cs),
            "images": len(cs) + 4, "version": "27.0 (demo)", "os": "Demo Linux"}


DEMO_FS = config.DATA_DIR / "demo-fs"


def _png(width: int, height: int) -> bytes:
    """A small sunset gradient as a PNG — no imaging library needed."""
    import struct
    import zlib
    rows = b""
    for y in range(height):
        t = y / max(height - 1, 1)
        r, g, b = int(255 - 70 * t), int(140 - 90 * t), int(60 + 110 * t)
        rows += b"\x00" + bytes((r, g, b)) * width
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


_DEMO_TREE = {
    "etc/hostname": "homeserver\n",
    "etc/hosts": "127.0.0.1 localhost\n127.0.1.1 homeserver\n192.168.1.10 homeserver.lan\n",
    "etc/fstab": ("UUID=8c1e-root  /            ext4  defaults        0 1\n"
                  "UUID=3F2A-EFI   /boot/efi    vfat  umask=0077      0 1\n"
                  "UUID=b7d1-usb   /mnt/backup  ext4  defaults,nofail 0 2\n"),
    "etc/docker/daemon.json": '{\n  "log-driver": "json-file",\n  "log-opts": {"max-size": "10m", "max-file": "3"}\n}\n',
    "etc/systemd/system/backup.service": ("[Unit]\nDescription=Nightly volume backup\n\n[Service]\nType=oneshot\n"
                                          "ExecStart=/srv/backup/backup.sh\n"),
    "etc/systemd/system/backup.timer": "[Timer]\nOnCalendar=*-*-* 02:30\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n",
    "home/admin/.bashrc": "alias dps='docker ps --format \"table {{.Names}}\\t{{.Status}}\"'\nexport EDITOR=nano\n",
    "home/admin/notes.md": ("# Homeserver notes\n\n| Service | URL | Notes |\n| --- | --- | --- |\n"
                            "| Nextcloud | cloud.example.com | files, calendar |\n"
                            "| Jellyfin | media.example.com | transcodes on the iGPU |\n"
                            "| Vaultwarden | vault.example.com | VPN only |\n\n"
                            "## To do\n\n- [x] Move backups to the USB drive\n- [ ] Raise MariaDB max_connections\n"),
    "home/admin/scripts/cleanup.sh": "#!/bin/sh\n# frees the Jellyfin transcode cache\nrm -rf /srv/jellyfin/cache/transcodes/*\n",
    "srv/README.md": "Every service lives in its own folder with a docker-compose.yml.\n",
    "srv/nextcloud/docker-compose.yml": ("services:\n  nextcloud:\n    image: nextcloud:31-apache\n    restart: unless-stopped\n"
                                         "    volumes:\n      - ./data:/var/www/html\n    env_file: .env\n"
                                         "  db:\n    image: mariadb:11\n    restart: unless-stopped\n"),
    "srv/nextcloud/.env": "MYSQL_DATABASE=nextcloud\nMYSQL_USER=nextcloud\nMYSQL_PASSWORD=change-me\n",
    "srv/jellyfin/docker-compose.yml": ("services:\n  jellyfin:\n    image: jellyfin/jellyfin:latest\n"
                                        "    devices:\n      - /dev/dri:/dev/dri\n    volumes:\n      - ./config:/config\n"
                                        "      - /mnt/backup/media:/media:ro\n"),
    "srv/vaultwarden/docker-compose.yml": ("services:\n  vaultwarden:\n    image: vaultwarden/server:latest\n"
                                           "    ports:\n      - 127.0.0.1:8081:80\n"),
    "srv/backup/backup.sh": "#!/bin/bash\nset -e\ntar --zstd -cf /mnt/backup/nightly/$(date +%F).tar.zst /srv\n",
    "var/log/syslog": "".join(f"Oct  8 0{h}:1{h} homeserver systemd[1]: Started backup.service - Nightly volume backup.\n"
                              for h in range(2, 8)),
    "var/log/auth.log": ("Oct  8 07:58:12 homeserver sshd[2210]: Accepted publickey for admin from 192.168.1.20\n"
                         "Oct  8 08:03:41 homeserver sshd[2299]: Failed password for root from 203.0.113.9\n"),
    "mnt/backup/nightly/README.txt": "Nightly archives of /srv, kept for 14 days.\n",
    "mnt/backup/media/README.txt": "Movies and music for Jellyfin.\n",
}


def seed_files() -> None:
    """A believable little server to browse in the demo: /etc, /home, /srv,
    logs and a USB backup drive — instead of the demo container's insides."""
    marker = DEMO_FS / ".seeded-v1"
    if marker.exists():
        return
    for rel, content in _DEMO_TREE.items():
        path = DEMO_FS / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    pictures = DEMO_FS / "home/admin/Pictures"
    pictures.mkdir(parents=True, exist_ok=True)
    (pictures / "sunset.png").write_bytes(_png(240, 160))
    for rel in ("opt", "root", "tmp", "mnt/backup/nightly", "srv/jellyfin/config", "srv/nextcloud/data"):
        (DEMO_FS / rel).mkdir(parents=True, exist_ok=True)
    for day in range(1, 8):
        (DEMO_FS / f"mnt/backup/nightly/2026-10-0{day}.tar.zst").write_bytes(b"\x28\xb5\x2f\xfd" + b"\0" * 2048)
    marker.write_text("1")


def devices() -> list[dict]:
    """A few signed-in devices for the settings page of the demo."""
    now = time.time()
    rows = [("This browser", "computer", "password", "198.51.100.20", 3, 0, True, False),
            ("iPhone", "phone", "pairing", "198.51.100.20", 41, 0.4, False, True),
            ("Safari on iPad", "tablet", "password", "203.0.113.7", 90, 70, False, False)]
    return [{"id": f"demo{i}", "name": name, "agent": name, "kind": kind, "via": via, "ip": ip,
             "created": now - days * 86400, "last": now - hours * 3600, "current": current,
             "push": push, "online": hours < 1}
            for i, (name, kind, via, ip, days, hours, current, push) in enumerate(rows)]


def storage() -> dict:
    gb = 1024 ** 3
    rows = [
        ("/", "/dev/nvme0n1p2", "ext4", "", "Samsung SSD 980", "nvme0n1", "nvme", False,
         "system", 476 * gb, 296 * gb),
        ("/mnt/backup", "/dev/sda1", "ext4", "Backup", "Portable SSD T7", "sda", "usb", False,
         "external", 931 * gb, 402 * gb),
        ("/boot/efi", "/dev/nvme0n1p1", "vfat", "", "Samsung SSD 980", "nvme0n1", "nvme", False,
         "boot", 1 * gb, int(0.04 * gb)),
    ]
    root = str(DEMO_FS)
    return {"unseen": [], "filesystems": [
        {"mount": m, "path": root if m == "/" else root + m, "device": dev, "fstype": fs,
         "label": label, "model": model,
         "disk": disk, "transport": tr, "removable": rem, "external": kind == "external",
         "kind": kind, "total": total, "used": used, "free": total - used,
         "percent": round(100 * used / total, 1), "browsable": kind != "boot"}
        for m, dev, fs, label, model, disk, tr, rem, kind, total, used in rows]}


def app_backups() -> dict:
    """A plan that has worked for a while."""
    now, gb = time.time(), 10 ** 9
    night = now - (now % 86400) + 2 * 3600 - (86400 if now % 86400 < 2 * 3600 else 0)
    rows = [("nextcloud", "Nextcloud", "Cloud", [("volume", "nextcloud_data", 14.2), ("volume", "nextcloud_db", .6)], 13.1),
            ("vaultwarden", "Vaultwarden", "Security", [("volume", "vaultwarden_data", .02)], .01),
            ("jellyfin", "Jellyfin", "Media", [("volume", "jellyfin_config", 1.1), ("folder", "/srv/media", 740)], .8),
            ("grafana", "Grafana", "Monitoring", [("volume", "grafana_data", .12)], .04)]
    apps, saved = [], []
    for app, name, category, sources, size in rows:
        apps.append({"id": app, "name": name, "icon": "", "icon_names": [app], "containers": [app], "category": category, "on": True, "error": "",
                     "last_ok": night, "size": int(sum(s for k, _, s in sources if s < 20) * gb),
                     "sources": [{"key": f"{kind}:{n}", "type": kind, "name": n, "at": "/data", "writes": s < 20, "more": False,
                                  "size": int(s * gb), "on": s < 20, "note": "" if s < 20 else "the app only reads it"}
                                 for kind, n, s in sources]})
        saved += [{"id": f"{name}/{day}", "app": app, "name": name, "icon": "", "category": category, "reason": "",
                   "time": night - day * 86400 + len(saved) * 40, "size": int(size * gb * (1 - day / 300)), "sources": []}
                  for day in range(7)]
    drives = [{k: d[k] for k in ("mount", "label", "model", "kind", "external", "free", "total")}
              for d in storage()["filesystems"] if d["kind"] != "boot"]
    return {"settings": {"target": "/mnt/backup", "every": "daily", "at": "02:00", "keep": 7}, "problem": "",
            "apps": apps, "backups": sorted(saved, key=lambda b: -b["time"]), "drives": drives, "unseen": [],
            "measuring": False, "next": night + 86400, "running": None}


_DEMO_FEED = [
    ("containers", "docker.restart", "nextcloud restarted", "", "info", "nextcloud"),
    ("security", "ssh.login", "admin logged in over SSH", "from 192.168.1.20 (publickey)", "info", "admin"),
    ("containers", "docker.health", "vaultwarden is healthy again", "", "ok", "vaultwarden"),
    ("updates", "docker.image.pull", "Image pulled: grafana/grafana:11.1.0", "", "ok", "grafana"),
    ("security", "ssh.failed", "37 failed SSH logins from 203.0.113.9", "tried: root, admin, ubnt", "warn", "203.0.113.9"),
    ("system", "systemd.finished", "Finished: Nightly volume backup", "", "ok", "backup"),
    ("app", "pocketadm.agent_tool", "The assistant acted", "run_command · docker compose pull jellyfin", "info", ""),
    ("network", "net.up", "Internet is back after about 2 min", "", "ok", ""),
    ("security", "fail2ban.ban", "fail2ban banned 198.51.100.4", "jail sshd", "info", "198.51.100.4"),
    ("updates", "apt.batch", "14 packages changed by apt", "openssl, libssl3, curl, git…", "info", ""),
]


_DEMO_AUDIT = [
    ("login", "192.168.1.20", "ui", "iPhone (password)", "ok"),
    ("container_action", "jellyfin", "ui", "restart", "ok"),
    ("agent_tool", "run_command", "agent", "docker compose pull jellyfin", "ok"),
    ("update_apply", "grafana/grafana:11.1.0", "ui", "", "ok"),
    ("login_failed", "192.168.1.31", "ui", "wrong password", "warn"),
    ("app_install", "Vaultwarden", "ui", "port 8222", "ok"),
    ("watch_run", "", "watch", "nothing new", "ok"),
]


def seed_audit() -> None:
    """The log every visitor sees: always this one, never what other visitors did
    (versions before 0.27 kept their sign-ins here, with the address)."""
    from . import activity, audit
    now = time.time()
    store.write_atomic(audit.LOG_FILE, "".join(json.dumps(
        {"t": round(now - (len(_DEMO_AUDIT) - i) * 5400, 3), "action": action, "target": target, "source": source,
         "detail": detail, "status": status, "actor": "admin"}) + "\n"
        for i, (action, target, source, detail, status) in enumerate(_DEMO_AUDIT)))
    if not activity.EVENTS:
        activity.load()
    ours = [e for e in activity.EVENTS if e.get("source") == "demo"]
    if len(ours) < len(activity.EVENTS):
        activity.EVENTS.clear()
        activity.EVENTS.extend(ours)
        store.write_atomic(activity.FILE, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in ours))


def start_activity() -> None:
    """A believable history, and now and then a new event — so the live feed
    in the demo shows what it does."""
    import asyncio
    from . import activity
    seed_audit()
    if not activity.EVENTS:
        now = time.time()
        for i, (cat, kind, title, detail, sev, target) in enumerate(_DEMO_FEED):
            activity.push(cat, kind, title, detail=detail, severity=sev, target=target,
                          source="demo", t=now - (len(_DEMO_FEED) - i) * 1900)

    async def ticker():
        rng = random.Random()
        while True:
            await asyncio.sleep(rng.uniform(25, 45))
            cat, kind, title, detail, sev, target = rng.choice(_DEMO_FEED)
            activity.push(cat, kind, title, detail=detail, severity=sev, target=target,
                          source="demo")

    tasks.spawn(ticker())
    tasks.every(3 * 3600, seed, "refreshing the demo")      # nobody meets "checked 3 weeks ago"


def accounts() -> dict:
    def row(id_, name, vendor, engine, key_provider, subscription, brand, *, key=False,
            signed=False, detail="", plan="", used=()):
        return {"id": id_, "name": name, "vendor": vendor, "engine": engine,
                "key_provider": key_provider, "subscription": subscription,
                "key_hint": "", "brand": brand, "key_set": key, "can_subscribe": bool(engine),
                "cli_installed": signed, "cli_version": "2.1.210" if signed else "",
                "signed_in": signed, "detail": detail, "plan": plan,
                "connected": key or signed, "used_for": list(used)}
    return {"accounts": [
        row("anthropic", "Claude", "Anthropic", "claude-code", "anthropic", "Claude Pro or Max",
            "anthropic", signed=True, detail="Signed in with your Claude subscription",
            plan="max", used=("Assistant",)),
        row("openai", "ChatGPT", "OpenAI", "codex", "openai", "ChatGPT Plus or Pro", "openai"),
        row("mistral", "Mistral", "Mistral AI", "mistral-vibe", "mistral",
            "Le Chat Pro, with Mistral Vibe", "mistral", key=True, used=("Watch", "Explanations")),
        row("openrouter", "OpenRouter", "OpenRouter", "", "openrouter", "", "openrouter"),
    ], "local": {"running": False, "base": "", "models": 0, "used_for": []},
        "routes": {
            "assistant": {"label": "Assistant", "provider": "claude-code", "model": "default",
                          "custom": True, "provider_label": "Claude Code"},
            "watch": {"label": "Watch", "provider": "mistral", "model": "mistral-medium-latest",
                      "custom": True, "provider_label": "Mistral API"},
            "insights": {"label": "Explanations", "provider": "mistral",
                         "model": "mistral-small-latest", "custom": True,
                         "provider_label": "Mistral API"}}}


# ============================================================ seed content
# A public demo looks dead if Vibe, Health and the bell are empty. Seed one
# believable finished agent session, a health report and a few notifications so
# a reviewer sees the whole product alive — without any live model or host.

import json  # noqa: E402
import secrets  # noqa: E402
import time  # noqa: E402

from . import config  # noqa: E402

_SEED_CHAT_ID = "de300000c0ffee01"


def _seed_chat() -> dict:
    t0 = _NOW - 3 * 3600
    messages = [
        {"role": "user",
         "content": "Jellyfin keeps buffering in the evenings. Can you find out why and fix it?"},
        {"role": "assistant",
         "content": "Let me look at how hard Jellyfin is working and check its recent logs.",
         "tool_calls": [{"id": "c1", "name": "run_command",
                         "args": {"command": "docker stats --no-stream jellyfin"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": "CONTAINER   CPU %     MEM USAGE / LIMIT\n"
                    "jellyfin    182.4%    1.83GiB / 8GiB"},
        {"role": "assistant",
         "content": "182% CPU means it is transcoding video on the CPU. Let me confirm from the logs.",
         "tool_calls": [{"id": "c2", "name": "run_command",
                         "args": {"command": "docker logs --tail 5 jellyfin"}}]},
        {"role": "tool", "tool_call_id": "c2",
         "content": "[INFO] Playback: DirectPlay not possible, falling back to transcode\n"
                    "[INFO] Transcoding H265 -> H264 (software, libx264)\n"
                    "[WARN] Encoder falling behind real-time"},
        {"role": "assistant",
         "content": "Found it. Jellyfin is **software-transcoding** every evening stream, so "
                    "the CPU maxes out and playback buffers. Your box has an Intel iGPU that can "
                    "do this in hardware (QSV) almost for free.\n\n"
                    "**Fix:** pass the iGPU into the container and enable QSV hardware "
                    "acceleration. I can add `devices: [/dev/dri:/dev/dri]` to the Jellyfin "
                    "compose and turn on QSV in its config — want me to apply it?\n\n"
                    "_(In this demo nothing is actually changed — this is a saved sample "
                    "conversation.)_"},
    ]
    return {"id": _SEED_CHAT_ID, "title": "Jellyfin keeps buffering in the evenings",
            "created": t0, "updated": t0 + 240, "archived": False,
            "messages": messages,
            "usage": {"input": 2140, "output": 386, "cost": 0.0, "turns": 1}}


def _seed_report() -> dict:
    now = time.time() - 1800
    checks = [
        {"id": "res-cpu", "group": "Resources", "title": "CPU & memory", "icon": "📊",
         "status": "ok", "summary": "Load is healthy, 15.3 GiB RAM free of 32 GiB."},
        {"id": "disk", "group": "Resources", "title": "Disk space", "icon": "💾",
         "status": "ok", "summary": "/ is 73% full (102 GB free)."},
        {"id": "ssh-root", "group": "SSH", "title": "SSH root login", "icon": "🔐",
         "status": "crit", "summary": "root may log in with a password — the first thing attackers try.",
         "recommendation": "Set `PermitRootLogin prohibit-password` in /etc/ssh/sshd_config and restart ssh."},
        {"id": "authlog", "group": "SSH", "title": "SSH login attempts", "icon": "🚪",
         "status": "warn", "summary": "1,204 failed logins in the last 24 hours, most of them for root.",
         "recommendation": "Harmless with keys only; turn password logins off."},
        {"id": "fail2ban", "group": "SSH", "title": "fail2ban", "icon": "🛡️",
         "status": "ok", "summary": "Active — 3 IPs currently banned on the sshd jail."},
        {"id": "docker-updates", "group": "Updates", "title": "Docker image updates", "icon": "⬆️",
         "status": "warn", "summary": "12 images have newer versions, 5 of them important.",
         "recommendation": "Review and apply from the Updates tab; snapshots let you roll back."},
        {"id": "backups", "group": "Backups", "title": "Backups", "icon": "🗄️",
         "status": "ok", "summary": "4 apps are copied to the backup drive every night."},
        {"id": "ports", "group": "Network", "title": "Exposed ports", "icon": "🌐",
         "status": "ok", "summary": "Only 80/443 are public; everything else is bound to localhost."},
    ]
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ("ok", "info", "warn", "crit")}
    return {"time": now, "duration": 1.9, "trigger": "scheduled", "counts": counts,
            "score": "crit", "checks": checks}


def _seed_notifications() -> list[dict]:
    """Watch messages as the real watch writes them: prose, with links."""
    base = time.time()
    raw = [
        ("important", "warn", "speedtest", "Speedtest Tracker does not start any more",
         "It stops a second after starting since its update this morning: the new version needs an "
         "APP_KEY, and the compose file has none. Your other apps are not affected. The assistant "
         "can add the key and start it again.",
         2 * 3600, [{"kind": "container", "label": "Open speedtest-tracker", "target": "speedtest-tracker"},
                    {"kind": "open", "label": "Health", "target": "checks"}]),
        ("info", "info", "disk-trend", "The disk fills up in about six weeks",
         "Root is at 73% and grew by 2.4 GB a day this week, mostly Jellyfin's transcode cache. "
         "At this pace it is full in roughly six weeks; clearing the cache frees about 9 GB.",
         20 * 3600, [{"kind": "open", "label": "Storage", "target": "storage"}]),
        ("critical", "crit", "nextcloud-down", "Nextcloud was down for 4 minutes",
         "Nextcloud stopped answering at 14:02 after its database ran out of connections; it "
         "recovered on its own at 14:06 when the cron job finished. If it happens again, raise "
         "max_connections in MariaDB.",
         2 * 86400, [{"kind": "container", "label": "Open nextcloud", "target": "nextcloud"}]),
    ]
    out = []
    import secrets
    for importance, status, topic, title, body, ago, actions in raw:
        out.append({"id": secrets.token_hex(5), "time": base - ago, "source": "watch",
                    "status": status, "title": title, "body": body, "fp": topic,
                    "count": 1, "last_seen": base - ago, "kind": "watch",
                    "importance": importance, "topic": topic, "actions": actions + [
                        {"kind": "assistant", "label": "Ask the assistant",
                         "prompt": f"The watch wrote: \"{body}\" — what should I do?"}],
                    "steps": [{"tool": "run_command", "detail": "docker ps -a --filter status=exited",
                               "output": "speedtest-tracker  Exited (1) 2 hours ago", "ms": 140}]})
    return out


def seed_channel() -> None:
    """The watch's channel in the demo: what it wrote on its own, and a short
    exchange with the user — refreshed when it has grown stale."""
    from . import channel
    try:
        data = json.loads(channel.CHANNEL_FILE.read_text())
        newest = max((m.get("t", 0) for m in data.get("messages", [])), default=0)
        if time.time() - newest < 86400 and any(m.get("topic") == "speedtest" for m in data["messages"]):
            return
    except (OSError, ValueError):
        pass
    now = time.time()

    def msg(ago, role, text, **fields):
        base = {"id": "m" + secrets.token_hex(5), "t": now - ago, "role": role, "text": text,
                "detail": "", "title": "", "importance": "info", "topic": "", "kind": "observe",
                "actions": [], "feedback": "", "reply_to": ""}
        base.update(fields)
        return base

    messages = [
        msg(3 * 86400, "watch", "I am keeping an eye on this server now. I write when something is "
            "worth knowing — usually rarely, and only critical things at night. Ask me anything here.",
            kind="system", title="The watch is on"),
        msg(2 * 86400, "watch", "Nextcloud was down for four minutes at 14:02 — its database ran "
            "out of connections. It recovered on its own when the cron job finished.",
            detail="MariaDB logged \"Too many connections\" 312 times between 14:02 and 14:06. "
                   "If it happens again, raise max_connections from 100 to 200 in the MariaDB config.",
            title="Nextcloud was down briefly", importance="critical", topic="nextcloud-down",
            kind="incident", actions=[{"kind": "container", "label": "Open nextcloud", "target": "nextcloud"}]),
        msg(20 * 3600, "watch", "The disk fills up in about six weeks at this pace — mostly "
            "Jellyfin's transcode cache.",
            detail="Root is at 73% and grew by 2.4 GB a day this week. Clearing "
                   "/var/lib/jellyfin/transcodes frees about 9 GB.",
            title="Disk full in about six weeks", topic="disk-trend",
            actions=[{"kind": "open", "label": "Storage", "target": "storage"}]),
        msg(19 * 3600, "user", "Is it safe to delete the transcode cache?", kind="chat"),
        msg(19 * 3600 - 40, "watch", "Yes — Jellyfin rebuilds it when someone watches something. "
            "Nothing is playing right now, so now is a good time.", kind="chat",
            actions=[{"kind": "container", "label": "Open jellyfin", "target": "jellyfin"}]),
        msg(2 * 3600, "watch", "Speedtest Tracker does not start any more since its update this "
            "morning: the new version needs an APP_KEY.",
            detail="speedtest-tracker exits with code 1 a second after starting (\"No application "
                   "encryption key has been specified\"). Add APP_KEY to its compose file, then start it.",
            title="Speedtest Tracker does not start", importance="important", topic="speedtest",
            kind="incident", actions=[{"kind": "container", "label": "Open speedtest-tracker",
                                       "target": "speedtest-tracker"},
                                      {"kind": "open", "label": "Health", "target": "checks"}]),
    ]
    try:
        channel.CHANNEL_FILE.write_text(json.dumps({"messages": messages, "read": now - 3 * 3600}))
    except OSError:
        pass


def watch_status() -> dict:
    return {
        "settings": {"enabled": True, "lang": "en", "timezone": "Europe/Berlin",
                     "interval_min": 180, "quiet_start": "23:00", "quiet_end": "07:30",
                     "info_per_day": 3, "important_per_day": 8, "weekly": True,
                     "knowledge": "Jellyfin is only used in the evenings.", "budget_usd": 5.0,
                     "push_min": "important", "ntfy_url": "", "matrix_homeserver": "",
                     "matrix_room": "", "matrix_token_set": False, "paused_until": 0, "mutes": []},
        "route": {"provider": "mistral", "model": "mistral-medium-latest",
                  "label": "Mistral API", "usable": True},
        "running": False, "paused": False, "quiet_now": False,
        "last_round": time.time() - 3600, "next_round": time.time() + 7200,
        "sent_today": {"critical": 0, "important": 1, "info": 0},
        "spent_30d": 0.84, "budget_left": 4.16, "pending_events": 0,
        "runs": [{"t": time.time() - 3600, "kind": "observe", "decision": "silent",
                  "reason": "all quiet", "provider": "mistral", "model": "mistral-medium-latest",
                  "cost": 0.03},
                 {"t": time.time() - 2 * 3600, "kind": "incident", "decision": "notify",
                  "importance": "important", "topic": "speedtest", "provider": "mistral",
                  "model": "mistral-medium-latest", "cost": 0.05}],
        "held": [], "memory": ["Disk / 73% on Monday", "Minecraft is stopped on purpose"],
    }


# ------------------------------------------------------------------ 0.26: inventory, notes, records

_DEMO_DOMAINS = [
    ("cloud.example.org", "nextcloud", 8081), ("tv.example.org", "jellyfin", 8096),
    ("music.example.org", "navidrome", 4533), ("vault.example.org", "vaultwarden", 8222),
    ("git.example.org", "gitea", 3002), ("status.example.org", "uptime-kuma", 3001),
    ("grafana.example.org", "grafana", 3000), ("pocketadm.example.org", "helmsman", 8090),
]

_DEMO_UNITS = [
    # unit, description, active, sub, enabled, custom, next, last, triggers
    ("backup-nightly.service", "Nightly backup to the USB drive", "inactive", "dead", "static",
     True, "", "", ""),
    ("backup-nightly.timer", "Run the nightly backup at 03:00", "active", "waiting", "enabled",
     True, "03:00 tonight", "03:00 today", "backup-nightly.service"),
    ("minecraft.service", "Minecraft server (Paper)", "active", "running", "enabled", True, "", "", ""),
    ("dyndns-update.timer", "Update the dynamic DNS record every 5 minutes", "active", "waiting",
     "enabled", True, "in 3 min", "2 min ago", "dyndns-update.service"),
    ("docker.service", "Docker Application Container Engine", "active", "running", "enabled",
     False, "", "", ""),
    ("ssh.service", "OpenBSD Secure Shell server", "active", "running", "enabled", False, "", "", ""),
    ("fail2ban.service", "Fail2Ban Service", "active", "running", "enabled", False, "", "", ""),
    ("wg-quick@wg0.service", "WireGuard via wg-quick(8) for wg0", "active", "exited", "enabled",
     False, "", "", ""),
    ("ufw.service", "Uncomplicated firewall", "active", "exited", "enabled", False, "", "", ""),
]


def _demo_unit(row: tuple) -> dict:
    unit, desc, active, sub, enabled, custom, nxt, last, triggers = row
    return {"unit": unit, "kind": "timer" if unit.endswith(".timer") else "service",
            "description": desc, "active": active, "sub": sub, "enabled": enabled,
            "result": "success", "since": "Mon 2026-10-05 08:12:44 UTC", "next_run": nxt,
            "last_run": last, "triggers": triggers, "triggered_by": "",
            "memory": 1_400_000_000 if unit.startswith("minecraft") else 0,
            "custom": custom, "path": f"/etc/systemd/system/{unit}" if custom else ""}


def server_users() -> tuple[dict, list[dict]]:
    """The accounts of the sample server, not those of the demo container."""
    def row(name, uid, gecos, role, groups=(), kind="human", admin=False, locked=False):
        home = "/root" if name == "root" else f"/home/{name}" if kind == "human" else "/nonexistent"
        return {"name": name, "uid": uid, "shell": "/bin/bash" if kind == "human" else "/usr/sbin/nologin", "home": home,
                "gecos": gecos, "groups": [name, *groups], "primary_group": name, "kind": kind, "is_admin": admin,
                "is_root": uid == 0, "locked": locked, "can_login": kind == "human" and not locked,
                "in_docker": "docker" in groups, "role": role}
    users = [row("root", 0, "root", "Administrator (root)", admin=True, locked=True),
             row("admin", 1000, "Admin", "Administrator", ("sudo", "docker"), admin=True),
             row("family", 1001, "Family", "Standard user"),
             *(row(n, uid, n, "Service account", kind="system", locked=True)
               for n, uid in (("daemon", 1), ("www-data", 33), ("systemd-network", 998), ("sshd", 106), ("minecraft", 990)))]
    host = inventory()["host"]
    return {"hostname": "homeserver", "os": host["os"], "os_id": "ubuntu", "kernel": host["kernel"], "arch": host["arch"],
            "in_container": True, "host_access": True, "manage_reason": "", "admin_group": "sudo",
            "counts": {"total": len(users), "human": 3, "admins": 2, "system": 5}}, users


def inventory() -> dict:
    stacks: dict[str, dict] = {}
    for c in list_containers(True):
        s = stacks.setdefault(c["compose_project"], {"project": c["compose_project"],
                                                     "dir": f"/srv/{c['compose_project']}",
                                                     "services": []})
        s["services"].append({"name": c["name"], "state": c["state"], "health": c["health"],
                              "image": c["image"], "ports": c["ports"]})
    units = [_demo_unit(r) for r in _DEMO_UNITS]
    return {
        "time": time.time(),
        "host": {"hostname": "homeserver", "os": "Ubuntu 24.04.1 LTS", "kernel": "6.8.0-45-generic",
                 "arch": "x86_64", "cores": 8, "memory": 32 * 1024 ** 3, "uptime": 12 * 86400 + 3600},
        "stacks": sorted(stacks.values(), key=lambda s: s["project"]),
        "containers": [],
        "domains": [{"domain": d, "target": f"http://{svc}:{port}", "host": svc, "port": port,
                     "tls": True, "enabled": True, "source": "Caddy", "service": svc}
                    for d, svc, port in _DEMO_DOMAINS],
        "services": [u for u in units if u["kind"] == "service"],
        "timers": [u for u in units if u["kind"] == "timer"],
        "cron": [{"schedule": "*/15 * * * *", "user": "root",
                  "command": "/usr/local/bin/check-certs --quiet", "file": "/etc/cron.d/check-certs"},
                 {"schedule": "@reboot", "user": "admin", "command": "/home/admin/bin/notify-boot.sh",
                  "file": "/var/spool/cron/crontabs/admin"}],
        "drives": [{k: d.get(k) for k in ("mount", "kind", "fstype", "label", "model", "total",
                                          "used", "free", "percent", "browsable")}
                   for d in storage()["filesystems"]],
    }


def unit_detail(unit: str) -> dict:
    row = next((r for r in _DEMO_UNITS if r[0] == unit), None)
    if not row:
        raise ValueError("No such unit in the demo")
    d = _demo_unit(row)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 3600))
    d["logs"] = "\n".join(f"{stamp} homeserver systemd[1]: {line}" for line in (
        f"Starting {unit} - {row[1]}…", f"Started {unit} - {row[1]}.",
        f"{unit}: Deactivated successfully." if row[2] == "inactive" else f"{unit}: running fine."))
    return d


def records(topic: str) -> str:
    texts = {
        "updates": "No image updates pending.\nUpdate runs in the last 7 days:\n- Tue 06.10 21:14 "
                   "update apply: nextcloud:29-apache (started by admin)\nThose services now:\n- "
                   "nextcloud (nextcloud:29-apache): running, healthy — Up 2 days",
        "metrics": "2016 samples:\n- System disk used: now 62.1%, change +1.4% (+0.20%/day)",
    }
    return texts.get(topic, "This is the demo: records are sample data.")


_DEMO_NOTES = [
    ("Backups run nightly at 03:00 to the USB drive mounted at /mnt/backup "
     "(backup-nightly.timer); keep 7 days.", "storage", ""),
    ("Compose stacks live under /srv/<stack>; change a service there with "
     "`docker compose up -d`, never with docker run.", "procedures", ""),
    ("All public services go through Caddy with Let's Encrypt; new apps get a "
     "subdomain of example.org.", "network", ""),
    ("The owner prefers short answers and wants to approve every restart of Nextcloud.",
     "preferences", ""),
    ("Nextcloud data is on the system disk under /srv/nextcloud/data (about 180 GB).",
     "services", "Nextcloud"),
]


def seed_notes() -> None:
    from . import memory
    if memory.FILE.exists():
        return
    now = time.time()
    memory.replace_all([{"id": f"m{i:06x}", "text": text, "topic": topic, "source": "assistant",
                         "created": now - (i + 2) * 86400, "updated": now - (i + 1) * 43200,
                         "pinned": i == 0, **({"subject": subj} if subj else {})}
                        for i, (text, topic, subj) in enumerate(_DEMO_NOTES)])
    if memory.PREVIOUS.exists():
        memory.PREVIOUS.unlink()


def seed() -> None:
    """Idempotently plant sample content so the demo isn't empty. Safe to call
    on every startup — each store is only seeded when it is still empty."""
    try:
        seed_notes()
        # a stable identity + skip the first-run wizard so the demo lands
        # straight on the dashboard (both survive a wiped volume — re-seeded here)
        if not config.get_server_name():
            config.set_server_name("PocketADM Demo")
        if not config.get_onboarded():
            config.set_onboarded()

        # the file browser shows the sample server, as if it were the host
        seed_files()
        from . import files
        files.HOST = str(DEMO_FS)
        config.settings["workspaces"] = [str(DEMO_FS)]

        chats_dir = config.DATA_DIR / "chats"
        chats_dir.mkdir(exist_ok=True)
        seed_chat_file = chats_dir / f"{_SEED_CHAT_ID}.json"
        if not seed_chat_file.exists():
            seed_chat_file.write_text(json.dumps(_seed_chat()))

        reports_dir = config.DATA_DIR / "reports"
        reports_dir.mkdir(exist_ok=True)
        for old in reports_dir.glob("*.json"):     # only ever written here
            old.unlink()
        rep = _seed_report()
        fname = time.strftime("%Y%m%d-%H%M%S", time.localtime(rep["time"])) + ".json"
        (reports_dir / fname).write_text(json.dumps(rep))

        # the watch's sample messages, refreshed when they have grown stale so a
        # visitor never meets "3 weeks ago" on the first screen
        notif_file = config.DATA_DIR / "notifications.json"
        try:
            existing = json.loads(notif_file.read_text()) if notif_file.exists() else []
        except ValueError:
            existing = []
        newest = max((n.get("time", 0) for n in existing), default=0)
        if not any(n.get("fp") == "speedtest" for n in existing) or time.time() - newest > 86400:
            notif_file.write_text(json.dumps(_seed_notifications()))
    except Exception:
        pass
