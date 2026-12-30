"""An update swaps the image and nothing else: what a container got from its old
image must not come along, and what makes it that container must not get lost."""
import asyncio
import json

import pytest

from server import config, dockerapi, jobs, recreate, snapshots, updates

OLD_ID = "a" * 64
VOL = "f" * 64
IMAGE_CFG = {"Env": ["PATH=/bin", "APP_VERSION=1"], "Cmd": ["serve"], "Entrypoint": ["/entry.sh"],
             "WorkingDir": "/app", "Labels": {"version": "1", "maintainer": "x"}, "User": "node",
             "ExposedPorts": {"80/tcp": {}}, "Volumes": {"/data": {}}, "StopSignal": "SIGQUIT",
             "Healthcheck": {"Test": ["CMD", "true"]}}


def container(**changes):
    d = {"Id": OLD_ID, "Name": "/app", "Image": "sha256:old", "State": {"Running": True},
         "Config": {"Hostname": OLD_ID[:12], "Image": "app:latest", **IMAGE_CFG,
                    "Env": ["TZ=UTC", *IMAGE_CFG["Env"]],
                    "Labels": {**IMAGE_CFG["Labels"], "com.docker.compose.project": "shop"}},
         "HostConfig": {"NetworkMode": "shop_default", "Binds": ["/srv/app:/config:rw"]},
         "Mounts": [{"Type": "bind", "Source": "/srv/app", "Destination": "/config", "RW": True},
                    {"Type": "volume", "Name": VOL, "Destination": "/data", "RW": True}],
         "NetworkSettings": {"Networks": {
             "proxy": {"Aliases": ["app"], "IPAMConfig": None},
             "shop_default": {"Aliases": ["app", "db", OLD_ID[:12]],
                              "IPAMConfig": {"IPv4Address": "172.20.0.9"}, "IPAddress": "172.20.0.9"}}}}
    for path, value in changes.items():
        where = d
        *parents, last = path.split("__")
        for p in parents:
            where = where[p]
        where[last] = value
    return d


def test_the_old_images_defaults_stay_behind():
    body, _, _ = recreate.build_spec(container(), IMAGE_CFG, "app:latest")
    assert body["Env"] == ["TZ=UTC"]
    assert body["Labels"] == {"com.docker.compose.project": "shop"}
    for key in ("Cmd", "Entrypoint", "WorkingDir", "User", "StopSignal", "Healthcheck", "Hostname"):
        assert key not in body, key
    assert not body["Volumes"] and not body["ExposedPorts"]


def test_what_somebody_chose_comes_along():
    d = container(Config__Cmd=["serve", "--debug"], Config__User="1000", Config__Hostname="shop",
                  Config__WorkingDir="/srv", Config__StopTimeout=60, Config__Domainname="lan")
    body, _, _ = recreate.build_spec(d, IMAGE_CFG, "app:latest")
    assert body["Cmd"] == ["serve", "--debug"] and "Entrypoint" not in body
    assert (body["User"], body["Hostname"], body["WorkingDir"], body["StopTimeout"], body["Domainname"]) \
        == ("1000", "shop", "/srv", 60, "lan")


def test_a_chosen_entrypoint_keeps_its_command():
    """Docker drops the image's command when an entrypoint is given."""
    body, _, _ = recreate.build_spec(container(Config__Entrypoint=["/mine.sh"]), IMAGE_CFG, "app:latest")
    assert body["Entrypoint"] == ["/mine.sh"] and body["Cmd"] == ["serve"]


def test_without_the_old_image_everything_is_kept():
    body, _, _ = recreate.build_spec(container(), None, "app:latest")
    assert body["Cmd"] == ["serve"] and "APP_VERSION=1" in body["Env"]


def test_unnamed_volumes_are_handed_over():
    body, _, kept = recreate.build_spec(container(), IMAGE_CFG, "app:latest")
    assert kept == ["/data"]
    assert body["HostConfig"]["Binds"] == ["/srv/app:/config:rw", f"{VOL}:/data"]
    # named in the settings already: nothing to add
    d = container(HostConfig__Binds=["shop_data:/data"])
    assert recreate.build_spec(d, IMAGE_CFG, "app:latest")[2] == []
    # the long form of an anonymous volume
    d = container(HostConfig__Mounts=[{"Type": "volume", "Target": "/data"}])
    body, _, kept = recreate.build_spec(d, IMAGE_CFG, "app:latest")
    assert kept == ["/data"] and body["HostConfig"]["Mounts"][0]["Source"] == VOL
    assert body["HostConfig"]["Binds"] == ["/srv/app:/config:rw"]


def test_networks_keep_aliases_and_fixed_addresses():
    body, more, _ = recreate.build_spec(container(), IMAGE_CFG, "app:latest")
    first = body["NetworkingConfig"]["EndpointsConfig"]
    assert first == {"shop_default": {"Aliases": ["app", "db"], "IPAMConfig": {"IPv4Address": "172.20.0.9"}}}
    assert more == {"proxy": {"Aliases": ["app"]}}


def test_sharing_another_containers_network():
    d = container(HostConfig__NetworkMode="container:old-vpn", HostConfig__PortBindings={"80/tcp": []},
                  HostConfig__VolumesFrom=["old-vpn:ro"], Config__Hostname="vpn")
    body, more, _ = recreate.build_spec(d, IMAGE_CFG, "app:latest", {"old-vpn": "new-vpn"})
    assert body["HostConfig"]["NetworkMode"] == "container:new-vpn"
    assert body["HostConfig"]["VolumesFrom"] == ["new-vpn:ro"]
    assert "Hostname" not in body and "NetworkingConfig" not in body and not more
    assert "PortBindings" not in body["HostConfig"]


def test_building_the_settings_does_not_change_the_original():
    d = container()
    before = json.dumps(d, sort_keys=True)
    recreate.build_spec(d, IMAGE_CFG, "app:latest", {"x": "y"})
    assert json.dumps(d, sort_keys=True) == before


# ------------------------------------------------------------- the swap

class Response:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class Engine:
    """Just enough Docker to see in which order things happen."""
    def __init__(self, new_state="running", refuse=""):
        self.calls, self.new_state, self.refuse = [], new_state, refuse

    async def request(self, method, path, **kw):
        self.calls.append(f"{method} {path.replace(OLD_ID, 'OLD')}"
                          + (f" {kw['params']['name'].rsplit('-', 1)[0]}" if (kw.get("params") or {}).get("name") else ""))
        if self.refuse and self.refuse in self.calls[-1]:
            return Response(500, {"message": "no"})
        return Response(201, {"Id": "NEW"})

    async def inspect(self, cid):
        if cid == "NEW":
            return {"Id": "NEW", "State": {"Status": self.new_state, "ExitCode": 3}, "RestartCount": 0}
        return container(NetworkSettings__Networks={})


@pytest.fixture
def engine(monkeypatch):
    def make(**kw):
        e = Engine(**kw)

        async def image(ref):
            return {"Id": "sha256:old", "Config": IMAGE_CFG}

        async def none(*a, **k):
            return []

        async def logs(cid, tail=0):
            return "\x1b[31mcannot open database\x1b[0m\n"
        monkeypatch.setattr(dockerapi, "client", lambda: e)
        monkeypatch.setattr(dockerapi, "inspect_container", e.inspect)
        monkeypatch.setattr(dockerapi, "inspect_image", image)
        monkeypatch.setattr(dockerapi, "list_containers", none)
        monkeypatch.setattr(dockerapi, "container_logs", logs)
        monkeypatch.setattr(recreate, "STEADY", 0)
        return e
    return make


def test_the_new_container_exists_before_the_old_one_stops(engine):
    e = engine()
    assert asyncio.run(recreate.recreate("app", lambda _: None)) == "NEW"
    assert e.calls == ["POST /containers/create app-new", "POST /containers/OLD/stop",
                       "POST /containers/OLD/rename app-old", "POST /containers/NEW/rename app",
                       "POST /containers/NEW/start", "DELETE /containers/OLD"]


def test_refused_settings_leave_the_running_one_alone(engine):
    e = engine(refuse="/containers/create")
    with pytest.raises(RuntimeError):
        asyncio.run(recreate.recreate("app", lambda _: None))
    assert e.calls == ["POST /containers/create app-new"]


def test_a_version_that_does_not_stay_up_is_taken_back(engine):
    e, said = engine(new_state="exited"), []
    with pytest.raises(recreate.Crashed) as err:
        asyncio.run(recreate.recreate("app", said.append))
    assert "exit code 3" in str(err.value)
    assert e.calls[-3:] == ["DELETE /containers/NEW", "POST /containers/OLD/rename app",
                            "POST /containers/OLD/start"]
    assert "DELETE /containers/OLD" not in e.calls
    assert any("cannot open database" in line and "\x1b" not in line for line in said)


# ------------------------------------------------------------- restore points

@pytest.fixture
def snaps(tmp_path, monkeypatch, clean_settings):
    monkeypatch.setattr(snapshots, "SNAP_FILE", tmp_path / "snapshots.json")
    monkeypatch.setattr(config, "save_settings", lambda s: None)
    return tmp_path


def test_a_restore_point_holds_what_really_runs(snaps, monkeypatch):
    """The tag may already point at an image that was pulled but never started."""
    asked, tagged = [], []

    async def image(ref):
        asked.append(ref)
        return {"Id": "sha256:" + ("run" if ref.startswith("sha256") else "new") + "0" * 12}

    async def tag(image_id, repo, tag_):
        tagged.append(image_id)
    monkeypatch.setattr(dockerapi, "inspect_image", image)
    monkeypatch.setattr(dockerapi, "tag_image", tag)
    asyncio.run(snapshots.create_snapshot("app:latest", ["app"], "sha256:running"))
    assert asked == ["sha256:running"] and tagged[0].startswith("sha256:run")


def test_a_rolled_back_container_still_belongs_to_its_image(snaps):
    snapshots._save([{"id": "1", "time": 1, "image": "app:latest", "ref": "helmsman/snapshot:app-1",
                      "image_id": "x", "containers": ["app"]}])
    assert snapshots.original_ref("helmsman/snapshot:app-1") == "app:latest"
    assert snapshots.original_ref("nginx:alpine") == "nginx:alpine"


def test_rollback_moves_the_name_back(snaps, monkeypatch):
    tagged = []

    async def tag(image_id, repo, tag_):
        tagged.append((image_id, repo, tag_))
    monkeypatch.setattr(dockerapi, "tag_image", tag)
    for ref, want in (("app:2", ("app", "2")), ("nginx", ("nginx", "latest")),
                      ("reg.lan:5000/app", ("reg.lan:5000/app", "latest"))):
        assert asyncio.run(snapshots._point_back({"image": ref, "ref": "helmsman/snapshot:s"})) == ref
        assert tagged[-1] == ("helmsman/snapshot:s", *want)
    pinned = {"image": "app@sha256:abc", "ref": "helmsman/snapshot:s"}
    assert asyncio.run(snapshots._point_back(pinned)) == "helmsman/snapshot:s"


def test_cleaning_up_spares_restore_points_and_pocketadm(snaps, monkeypatch):
    images = [{"Id": "used", "RepoTags": ["app:latest"]}, {"Id": "old", "RepoTags": ["app:1"]},
              {"Id": "snap", "RepoTags": ["helmsman/snapshot:app-1"]},
              {"Id": "both", "RepoTags": ["db:1", "helmsman/snapshot:db-1"]},
              {"Id": "own", "RepoTags": ["helmsman:latest", "helmsman:before"]},
              {"Id": "dangling", "RepoTags": []}]
    removed = []

    async def listing():
        return images

    async def raw():
        return [{"ImageID": "used"}]

    async def size():
        return 100 - len(removed)

    async def remove(ref):
        removed.append(ref)
        return True
    for name, fn in (("list_images", listing), ("containers_raw", raw), ("images_size", size),
                     ("remove_image", remove)):
        monkeypatch.setattr(dockerapi, name, fn)
    monkeypatch.setattr(snapshots.hostrun, "HELPER_IMAGE", "helmsman:latest")
    out = asyncio.run(snapshots.remove_unused_images(lambda _: None))
    assert removed == ["app:1", "db:1", "dangling"]
    assert out == {"removed": 3, "restore_points": 2, "freed": 3}


# ------------------------------------------------------------- the update list

@pytest.fixture
def registry(snaps, monkeypatch):
    state = {"remote": "sha256:bad"}

    async def containers(all_=True):
        return [{"id": "1", "name": "app", "image": "app:latest", "ports": []}]

    async def image(ref):
        return {"Id": "sha256:x", "Created": "", "RepoDigests": ["app@sha256:good"], "Config": {}}

    async def remote(*a):
        return state["remote"]

    async def nothing(*a):
        return {}
    monkeypatch.setattr(dockerapi, "list_containers", containers)
    monkeypatch.setattr(dockerapi, "inspect_image", image)
    monkeypatch.setattr(updates, "remote_digest", remote)
    monkeypatch.setattr(updates, "remote_image_info", nothing)
    monkeypatch.setattr(updates, "SEEN_FILE", snaps / "seen.json")
    return state


def check():
    return asyncio.run(updates.check_docker_updates(force=True))[0]


def test_a_version_somebody_left_is_not_offered_again(registry):
    assert check()["update_available"]
    snapshots.hold("app:latest", "sha256:bad")
    entry = check()
    assert not entry["update_available"] and entry["held"]
    registry["remote"] = "sha256:fixed"
    assert check()["update_available"] and snapshots.held("app:latest") == ""


def test_a_second_tap_follows_the_running_update(monkeypatch):
    async def scenario():
        gate = asyncio.Event()

        async def slow(*a, **k):
            await gate.wait()
        monkeypatch.setattr(updates, "_update_one", slow)
        first, second = updates.start_update_job("x:1"), updates.start_update_job("x:1")
        gate.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return first, second
    first, second = asyncio.run(scenario())
    assert first is second
    jobs._jobs.pop(first.id, None)
