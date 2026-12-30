"""Installing an app either works or leaves no trace, and never touches data
that was there before."""
import asyncio
import functools
import json

import pytest

from server import appstore, hostnet



def run(test):
    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        asyncio.run(test(*args, **kwargs))
    return wrapper


APP = {"id": "notes", "name": "Notes", "category": "x", "fields": [
    {"key": "PORT", "label": "Web port", "default": "8080"},
    {"key": "DB_PASSWORD", "label": "Database password", "default": "published"}],
    "compose": 'services:\n  notes:\n    image: notes:1\n    environment:\n      DB_PASSWORD: {{DB_PASSWORD}}\n'
               '    ports:\n      - "127.0.0.1:{{PORT}}:80"\n    volumes:\n      - notes:/data\nvolumes:\n  notes:\n'}
GOOD = {"PORT": "8080", "DB_PASSWORD": "mine"}


@pytest.fixture()
def shop(monkeypatch, tmp_path):
    """A server whose Docker does what `shop` says."""
    class Shop:
        calls, fail, containers, volumes, dir = [], "", [], [], tmp_path / "notes"

    async def compose(app_id, *args, timeout=0, log=None):
        verb = next(a for a in args if a in ("pull", "up", "down"))
        Shop.calls.append((verb, *[a for a in args if a == "-v"]))
        if verb == Shop.fail:
            Shop.fail = ""
            raise RuntimeError("it broke")
        if verb == "up":
            Shop.volumes = ["helmsman-notes_notes"]
            Shop.compose_seen = (tmp_path / "notes" / "docker-compose.yml").read_text()
        if "-v" in args:
            Shop.volumes = []
        return ""

    async def containers(all_=True):
        return Shop.containers

    async def volumes(app_id):
        return list(Shop.volumes)

    async def settles(app_id, log):
        if Shop.fail == "settle":
            Shop.fail = ""
            raise RuntimeError("notes does not stay up")

    Shop.calls, Shop.volumes, Shop.containers, Shop.fail = [], [], [], ""
    monkeypatch.setattr(appstore, "APPS_DIR", tmp_path)
    monkeypatch.setattr(appstore, "catalog", lambda: [json.loads(json.dumps(APP))])
    monkeypatch.setattr(appstore, "_compose", compose)
    monkeypatch.setattr(appstore, "volumes", volumes)
    monkeypatch.setattr(appstore, "_settles", settles)
    monkeypatch.setattr(appstore.dockerapi, "list_containers", containers)
    monkeypatch.setattr(hostnet, "listening", lambda: {22, 9000})
    return Shop


@run
async def test_install_and_uninstall_keep_the_data_and_the_password(shop):
    await appstore.install("notes", GOOD, "network")
    assert '"0.0.0.0:8080:80"' in shop.compose_seen and "DB_PASSWORD: mine" in shop.compose_seen
    assert appstore.is_installed("notes")

    await appstore.uninstall("notes")
    assert not appstore.is_installed("notes") and shop.volumes
    again = appstore.offer()[0]
    assert again["kept_data"] and again["access"] == "network"
    assert {f["key"]: f["default"] for f in again["fields"]} == GOOD

    await appstore.uninstall("notes", remove_data=True)
    assert not shop.dir.exists()


@run
async def test_a_failed_download_touches_nothing(shop):
    shop.fail = "pull"
    with pytest.raises(RuntimeError):
        await appstore.install("notes", GOOD)
    assert shop.calls == [("pull",)] and not shop.dir.exists()


@pytest.mark.parametrize("where", ["up", "settle"])
@run
async def test_an_app_that_does_not_start_leaves_no_trace(shop, where):
    shop.fail = where
    with pytest.raises(RuntimeError):
        await appstore.install("notes", GOOD)
    assert shop.calls[-1] == ("down", "-v") and not shop.dir.exists()


@run
async def test_a_failed_install_keeps_older_data(shop):
    await appstore.install("notes", GOOD)
    await appstore.uninstall("notes")
    shop.fail = "settle"
    with pytest.raises(RuntimeError):
        await appstore.install("notes", {**GOOD, "PORT": "8081"})
    assert shop.calls[-1] == ("down",) and shop.volumes
    assert not appstore.is_installed("notes") and appstore.saved_values("notes")["DB_PASSWORD"] == "mine"


@run
async def test_changed_settings_that_do_not_work_are_taken_back(shop):
    await appstore.install("notes", GOOD, "server")
    was = (shop.dir / "docker-compose.yml").read_text()
    shop.fail = "settle"
    with pytest.raises(RuntimeError):
        await appstore.install("notes", {"PORT": "8099"}, "network")
    assert (shop.dir / "docker-compose.yml").read_text() == was and shop.calls[-1] == ("up",)
    assert appstore.saved_values("notes")["PORT"] == "8080"


@run
async def test_a_used_port_is_named_with_a_free_one(shop):
    with pytest.raises(appstore.PortTaken) as e:
        await appstore.install("notes", {**GOOD, "PORT": "9000"})
    assert e.value.key == "PORT" and e.value.free == 9001 and not shop.calls
    shop.containers = [{"id": "1", "name": "shop", "state": "running", "compose_project": "other",
                        "ports": [{"public": 8080, "private": 80, "type": "tcp"}]}]
    with pytest.raises(appstore.PortTaken, match="shop"):
        await appstore.install("notes", GOOD)
    shop.containers[0]["compose_project"] = "helmsman-notes"        # its own port is not taken
    await appstore.install("notes", GOOD)


@run
async def test_the_published_password_is_refused_and_a_new_one_offered(shop):
    with pytest.raises(ValueError, match="choose your own"):
        await appstore.install("notes", {})
    a, b = (appstore.offer()[0]["fields"][1]["default"] for _ in range(2))
    assert a != b and len(a) >= 20


@run
async def test_an_install_from_before_keeps_its_password(shop):
    shop.dir.mkdir()
    (shop.dir / "docker-compose.yml").write_text(
        APP["compose"].replace("{{PORT}}", "8080").replace("{{DB_PASSWORD}}", "published"))
    assert appstore.saved_values("notes") == {"PORT": "8080", "DB_PASSWORD": "published"}
    await appstore.install("notes", {"PORT": "8081"})
    assert "DB_PASSWORD: published" in shop.compose_seen
    await appstore.uninstall("notes")
    assert appstore.saved_values("notes")["DB_PASSWORD"] == "published"


def test_every_template_reads_back_its_own_values():
    for app in json.loads(appstore.CATALOG_FILE.read_text())["apps"]:
        values = {f["key"]: "4711" if f["key"].endswith("PORT") else "/srv/my-value" for f in app.get("fields", [])}
        text, used = appstore.render(app, values)
        assert appstore._values_in(text, app["compose"]) == used == values, app["id"]


@pytest.mark.parametrize("text, plain", [
    ("Error response from daemon: Bind for 0.0.0.0:8080 failed: port is already allocated", "Port 8080 is already used"),
    ("listen tcp4 0.0.0.0:53: bind: address already in use", "Port 53 is already used"),
    ("write /var/lib/x: no space left on device", "The disk is full."),
    ("something else", "something else")])
def test_compose_errors_in_plain_words(text, plain):
    assert appstore._plain(text).startswith(plain)


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", "UPPER"])
def test_app_ids_stay_in_their_folder(bad):
    with pytest.raises(ValueError):
        appstore._dir(bad)


def test_the_hosts_network_is_read_from_proc(monkeypatch):
    tcp = ("  sl  local_address rem_address   st\n   0: 0100007F:1F90 00000000:0000 0A 0\n"
           "   1: 0100007F:0050 0100007F:9999 01 0\n")
    trie = ("  |-- 192.168.1.5\n      /32 host LOCAL\n  |-- 127.0.0.1\n      /32 host LOCAL\n"
            "  |-- 8.8.4.4\n      /32 host LOCAL\n")
    monkeypatch.setattr(hostnet, "_proc", lambda name: {"tcp": tcp, "tcp6": "", "fib_trie": trie}[name])
    assert hostnet.listening() == {8080}
    assert hostnet.addresses() == ["192.168.1.5", "8.8.4.4"] and hostnet.public_ipv4() == "8.8.4.4"
    assert hostnet.free_port(8080) == 8081
