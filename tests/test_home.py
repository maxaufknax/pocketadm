"""Home: what is really broken, where each app opens, what is worth telling."""
import asyncio
import time

import pytest
from starlette.testclient import TestClient

from server import activity, auth, config, home, main


def container(name, state="running", status="Up 2 days", **kw):
    return {"id": name + "-id", "name": name, "image": name, "state": state, "status": status, "health": "",
            "ports": [], "service": {"category": "Service"}, "display_name": name.title(), **kw}


def group(name, *members, **kw):
    members = members or (container(name),)
    return {"id": name, "name": name.title(), "containers": list(members), "primary": members[0]["id"],
            "running": sum(m["state"] == "running" for m in members), "total": len(members), "state": "running", **kw}


@pytest.mark.parametrize("state,status,health,expected", [
    ("running", "Up 3 days (healthy)", "healthy", None),
    ("running", "Up 3 days (unhealthy)", "unhealthy", "warn"),
    ("restarting", "Restarting (1) 3 seconds ago", "", "crit"),
    ("exited", "Exited (0) 2 hours ago", "", None),          # finished
    ("exited", "Exited (143) 2 hours ago", "", None),        # docker stop
    ("exited", "Exited (1) 2 hours ago", "", "crit"),
    ("exited", "Exited (1) 5 months ago", "", None),         # known for long
    ("exited", "Exited (1) About an hour ago", "", "crit"),
    ("exited", "Exited (1) Less than a second ago", "", "crit"),
])
def test_only_what_is_broken_counts(state, status, health, expected):
    found = home.broken([group("app", container("app", state, status, health=health))])
    assert [f["severity"] for f in found] == ([expected] if expected else [])


def test_an_app_is_reported_once_with_its_worst_part():
    g = group("cloud", container("cloud"), container("cloud-cron", "exited", "Exited (1) 1 hour ago"),
              container("cloud-db", "restarting", "Restarting (1) 1 second ago"))
    [found] = home.broken([g])
    assert found["severity"] == "crit" and "Cloud-Db" in found["text"]


def test_where_an_app_opens(clean_settings):
    port = lambda public, private, ip="0.0.0.0": {"public": public, "private": private, "type": "tcp", "ip": ip}
    groups = [group("photos", container("photos", ports=[port(2342, 2342)])),
              group("db", container("db", ports=[port(5432, 5432)])),
              group("local", container("local", ports=[port(8080, 80, "127.0.0.1")])),
              group("cloud", container("cloud", ports=[port(8081, 80, "127.0.0.1")]))]
    found = [{"domain": "cloud.example.org", "service": "cloud", "enabled": True, "tls": True},
             {"domain": "*.example.org", "service": "local", "enabled": True, "tls": True},
             {"domain": "old.example.org", "service": "db", "enabled": False, "tls": True}]
    tiles = {t["id"]: t for t in home.tiles(groups, found)}
    assert set(tiles) == {"photos", "cloud"}          # a database has no page, 127.0.0.1 cannot be opened
    assert tiles["cloud"]["url"] == "https://cloud.example.org" and tiles["photos"]["port"] == 2342


def test_news_since_the_last_visit(monkeypatch):
    now = time.time()
    monkeypatch.setattr(activity, "EVENTS", type(activity.EVENTS)(maxlen=100))
    for t, kind, sev in ((now - 9000, "docker.die", "warn"), (now - 60, "docker.die", "warn"),
                         (now - 50, "docker.die", "warn"), (now - 40, "docker.start", "ok")):
        activity.EVENTS.append({"id": str(t), "t": t, "category": "containers", "kind": kind, "title": "web exited",
                                "detail": "", "severity": sev, "target": "web", "source": "docker"})
    news = home._news(now - 3600)
    assert news["total"] == 3 and news["problems"] == 2
    assert [(e["kind"], e["times"]) for e in news["events"]] == [("docker.die", 2)]


def test_the_request_works_without_docker(clean_settings, monkeypatch):
    async def no():
        return False
    monkeypatch.setattr(home.dockerapi, "available", no)
    monkeypatch.setattr(home.files, "storage", lambda: {"filesystems": [
        {"mount": "/", "percent": 97, "total": 100, "free": 3e9, "kind": "system", "path": "/host"},
        {"mount": "/nas", "percent": 99, "total": 100, "free": 1e9, "kind": "network"}]})
    c = TestClient(main.app)
    h = {"Authorization": "Bearer " + auth.issue_token(ttl=60)}
    r = c.get("/api/home?since=1", headers=h).json()
    assert r["docker"] is False and r["apps"] == []
    assert [a["title"] for a in r["attention"] if a["icon"] == "hard-drive"] == ["The system disk is 97 % full"]
    assert c.post("/api/home/apps", json={"hidden": ["b", "a", "b"]}, headers=h).json()["ok"]
    assert config.settings["home_hidden"] == ["a", "b"]


def test_domains_are_asked_for_rarely(monkeypatch):
    asked = []

    async def look(containers):
        asked.append(len(containers))
        return [{"domain": "a.example.org"}]
    monkeypatch.setattr(home.inventory, "_domains", look)
    monkeypatch.setattr(home, "_domains", {"time": 0.0, "list": [], "names": ()})

    async def run():
        one = [container("a")]
        await asyncio.gather(*(home.domains(one) for _ in range(4)))
        await home.domains([*one, container("b")])     # a new container may be a new app
    asyncio.run(run())
    assert asked == [1, 2]
