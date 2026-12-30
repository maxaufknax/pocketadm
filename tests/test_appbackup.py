"""App backups: what belongs in one, when, where, and that a damaged or
misplaced one is noticed. The copying itself needs a real Docker."""
import asyncio
import functools
import json
import os
import time
from datetime import datetime

import pytest

from server import appbackup, config, files


def run(test):
    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        asyncio.run(test(*args, **kwargs))
    return wrapper


@pytest.fixture()
def drive(monkeypatch, tmp_path):
    """A connected backup drive, and an own state."""
    usb = tmp_path / "usb"
    usb.mkdir()
    mounts = {"filesystems": [{"mount": "/"}, {"mount": str(usb)}], "unseen": []}
    monkeypatch.setattr(config, "settings", {})
    monkeypatch.setattr(config, "save_settings", lambda s: None)
    monkeypatch.setattr(appbackup, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(appbackup, "STANDING", tmp_path / "standing.json")
    monkeypatch.setattr(files, "roots", lambda: [str(tmp_path)])
    monkeypatch.setattr(files, "storage", lambda: mounts)
    monkeypatch.setattr(appbackup, "_sizes", {})
    appbackup.update_settings({"target": str(usb)})
    return usb


def backup(drive, app="wiki", name="Wiki", stamp="2026-01-01 03-00-00", when=1.0, reason="", finished=True, data=b"x" * 5000):
    folder = drive / appbackup.FOLDER / appbackup._folder_name(app, name) / stamp
    folder.mkdir(parents=True)
    out = appbackup._Archive(folder / "data-0.tar.gz")
    out.add(data)
    entry = {"key": "volume:wiki", "type": "volume", "name": "wiki", "at": "/data", "archive": "data-0.tar.gz", "file": False, **out.close()}
    (folder / "manifest.json").write_text(json.dumps({
        "kind": appbackup.KIND, "app": app, "name": name, "time": when, "reason": reason, "finished": finished,
        "sources": [entry], "size": entry["bytes"], "containers": []}))
    return folder


def container(*mounts):
    return {"Id": "1" * 64, "Mounts": list(mounts)}


def bind(source, rw=True, at="/x"):
    return {"Type": "bind", "Source": source, "Destination": at, "RW": rw}


def test_data_is_included_and_the_servers_own_parts_are_not(monkeypatch):
    monkeypatch.setattr(appbackup, "_sizes", {"folder:/srv/films": (1, 10 ** 12, True)})
    raw = [container({"Type": "volume", "Name": "db", "Destination": "/var/lib/db", "RW": True}, bind("/srv/wiki"),
                     bind("/srv/wiki/uploads"), bind("/srv/films"), bind("/srv/music", rw=False), bind("/var/run/docker.sock"),
                     bind("/etc/localtime"), bind("/"), bind("/proc"), bind("/run/dbus"), bind("/srv/app/app.sock"))]
    found = {x["key"]: x for x in appbackup._sources(raw, "wiki", appbackup.DEFAULTS)}
    assert set(found) == {"volume:db", "folder:/srv/wiki", "folder:/srv/films", "folder:/srv/music"}
    assert {k for k, x in found.items() if x["on"]} == {"volume:db", "folder:/srv/wiki"}
    chosen = {**appbackup.DEFAULTS, "take": ["wiki|folder:/srv/music"], "skip": ["wiki|volume:db"]}
    assert {x["key"] for x in appbackup._sources(raw, "wiki", chosen) if x["on"]} == {"folder:/srv/wiki", "folder:/srv/music"}


def test_a_folder_with_the_backups_in_it_is_never_copied(drive):
    around = {"key": f"folder:{drive.parent}", "on": False, "holds": True}
    chosen = {**appbackup.settings(), "take": [f"files|{around['key']}"]}
    found = appbackup._sources([container(bind(str(drive.parent)), bind(str(drive.parent) + "-other"))], "files", chosen)
    assert {k: next(x for x in found if x["key"] == around["key"])[k] for k in around} == around
    assert [x["on"] for x in found if x["key"] != around["key"]] == [True]


@run
async def test_a_restore_does_not_clear_the_backups(drive, monkeypatch):
    folder = backup(drive)
    m = json.loads((folder / "manifest.json").read_text())
    m["sources"][0].update(key=f"folder:{drive}", type="folder", name=str(drive))
    (folder / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(ValueError, match="backups themselves"):
        await appbackup.restore(appbackup._id(folder), lambda line: None)


def test_a_network_others_use_stays_up():
    def one(n, mode="bridge", state="running"):
        return {"Id": str(n) * 64, "State": state, "HostConfig": {"NetworkMode": mode}}
    vpn, app = {"id": "1" * 12, "ports": []}, {"id": "2" * 12, "ports": []}
    raw = [one(1), one(2, "container:" + "1" * 64)]
    assert appbackup._needed_by_others([vpn], raw)
    assert not appbackup._needed_by_others([vpn, app], raw) and not appbackup._needed_by_others([app], raw)
    assert not appbackup._needed_by_others([vpn], [one(1), one(2, "container:" + "1" * 64, "exited")])
    assert appbackup._needed_by_others([{"id": "3" * 12, "ports": [{"public": 443}]}], raw)


@run
async def test_what_lends_its_network_stops_last_and_starts_first(drive, monkeypatch):
    calls = []

    async def call(method, path, what, ok=(), **kwargs):
        calls.append(path.removeprefix("/containers/"))
    monkeypatch.setattr(appbackup, "_call", call)
    members = [{"id": c * 12, "name": n, "state": "running", "role": r} for c, n, r in
               (("1", "vpn", "App"), ("2", "loader", "App"), ("3", "db", "Database"))]
    raw = [{"Id": "2" * 64, "State": "running", "HostConfig": {"NetworkMode": "container:" + "1" * 64}}]
    await appbackup._start(await appbackup._stop(members, raw, lambda line: None), lambda line: None)
    assert calls == ["loader/stop", "db/stop", "vpn/stop", "vpn/start", "db/start", "loader/start"]


def test_an_unplugged_drive_is_noticed(drive):
    assert appbackup._root(appbackup.settings()) == drive / appbackup.FOLDER
    files.storage()["filesystems"].pop()                # its folder is still there, on the system disk
    with pytest.raises(appbackup.NotConnected):
        appbackup._root(appbackup.settings())
    files.storage()["unseen"].append({"mount": str(drive), "label": ""})
    with pytest.raises(appbackup.NotConnected, match="Restart PocketADM"):
        appbackup.update_settings({"target": str(drive)})


def test_damage_is_found(drive):
    folder = backup(drive, data=os.urandom(200_000))
    entry = json.loads((folder / "manifest.json").read_text())["sources"][0]
    path = folder / "data-0.tar.gz"
    assert path.stat().st_mode & 0o077 == 0
    appbackup._check(path, entry)
    good = path.read_bytes()
    for bad in (good[:-10], good[:5000] + b"?" + good[5001:], b""):
        path.write_bytes(bad)
        with pytest.raises(RuntimeError, match="damaged"):
            appbackup._check(path, entry)


def test_old_backups_go_and_nothing_else(drive):
    now = time.time()
    for n in range(5):
        backup(drive, stamp=f"day {n}", when=now - 1000 + n)
    backup(drive, stamp="safety", when=now - 3 * 86400, reason="before a restore")
    backup(drive, stamp="old safety", when=now - 20 * 86400, reason="before a restore")
    backup(drive, stamp="broken off", when=now - 2 * 86400, finished=False)
    home = drive / appbackup.FOLDER / "Wiki"
    (home / "my own notes").mkdir()
    appbackup._prune("wiki", "Wiki", 2, lambda line: None)
    assert {p.name for p in home.iterdir()} == {"day 3", "day 4", "safety", "my own notes"}


def test_apps_with_the_same_name_do_not_share_a_folder(drive):
    assert appbackup._folder_name("nextcloud", "Nextcloud") == "Nextcloud"
    assert appbackup._folder_name("db", "Postgres") != appbackup._folder_name("db2", "Postgres")
    assert "/" not in appbackup._folder_name("../x", "a/b")


@pytest.mark.parametrize("bad", ["", "x", "../x", "Wiki/..", "/etc/passwd", "a/b/c", "Wiki/none"])
def test_only_backups_can_be_addressed(drive, bad):
    backup(drive)
    with pytest.raises(ValueError):
        appbackup.delete(bad)
    assert [b["id"] for b in appbackup.listing()] == ["Wiki/2026-01-01 03-00-00"]


def test_deleting_the_last_one_leaves_no_empty_folder(drive):
    backup(drive)
    appbackup.delete("Wiki/2026-01-01 03-00-00")
    assert not (drive / appbackup.FOLDER / "Wiki").exists()


@pytest.mark.parametrize("every, now, due", [
    ("daily", "2026-12-30 02:00", "2026-12-29 03:00"),
    ("daily", "2026-12-30 03:00", "2026-12-30 03:00"),
    ("weekly", "2026-12-30 12:00", "2026-12-27 03:00"),         # a Wednesday; the 27th is a Sunday
    ("weekly", "2026-12-27 02:59", "2026-12-20 03:00")])
def test_when_a_backup_is_due(every, now, due):
    s = {**appbackup.DEFAULTS, "every": every}
    assert appbackup._slot(s, datetime.fromisoformat(now)) == datetime.fromisoformat(due)


@run
async def test_the_schedule_runs_once_and_asks_again_for_a_missing_drive(drive, monkeypatch):
    runs, pushed = [], []

    async def fake_run(only="", log=None):
        runs.append(1)
        if len(runs) == 1:
            raise appbackup.NotConnected("The drive is not connected")
        return ""
    monkeypatch.setattr(appbackup, "run", fake_run)
    monkeypatch.setattr(appbackup.push, "notify", lambda *a, **k: pushed.append(a))
    await appbackup.tick()
    assert not runs                                     # just set up: the next one is the next night
    appbackup._note(slot=0)
    await appbackup.tick()
    await appbackup.tick()
    assert len(runs) == 1 and len(pushed) == 1 and appbackup.attention()
    appbackup._note(retry=0)
    await appbackup.tick()
    await appbackup.tick()
    assert len(runs) == 2 and not appbackup.attention()


@run
async def test_what_a_crash_left_standing_is_started(drive, monkeypatch):
    calls = []

    async def call(method, path, what, ok=(), **kwargs):
        calls.append(path)

    async def yes():
        return True

    async def none():
        return []
    monkeypatch.setattr(appbackup, "_call", call)
    monkeypatch.setattr(appbackup.dockerapi, "available", yes)
    monkeypatch.setattr(appbackup.dockerapi, "containers_raw", none)
    appbackup.STANDING.write_text(json.dumps({"names": ["db", "wiki"], "time": 1}))
    await appbackup.recover()
    assert calls == ["/containers/db/start", "/containers/wiki/start"] and not appbackup.STANDING.exists()


@run
async def test_a_container_that_does_not_stop_leaves_the_others_running(drive, monkeypatch):
    calls = []

    async def call(method, path, what, ok=(), **kwargs):
        calls.append(path.removeprefix("/containers/"))
        if path == "/containers/db/stop":
            raise RuntimeError("db did not stop")
    monkeypatch.setattr(appbackup, "_call", call)
    members = [{"id": "d", "name": "db", "state": "running", "role": "Database"}, {"id": "w", "name": "wiki", "state": "running", "role": "App"},
               {"id": "o", "name": "old", "state": "exited", "role": "App"}]
    with pytest.raises(RuntimeError):
        await appbackup._stop(members, [], lambda line: None)
    assert calls == ["wiki/stop", "db/stop", "db/start", "wiki/start"]


def test_settings_are_checked(drive):
    for bad in ({"every": "hourly"}, {"at": "25:00"}, {"at": "3"}, {"target": str(drive / "nowhere")}):
        with pytest.raises((ValueError, OSError)):
            appbackup.update_settings(bad)
    assert appbackup.update_settings({"keep": 500})["keep"] == 60
