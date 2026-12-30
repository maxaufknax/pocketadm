"""What a slip on a phone, a broken connection or an odd file must not cost."""
import errno
import io
import os
import stat
import tarfile
import time
import zipfile

import pytest

from server import ai, config, files, trash


@pytest.fixture
def tree(tmp_path, monkeypatch, clean_settings):
    root = tmp_path / "root"
    for d in ("srv/app", "etc", "proc/1", "root", "mnt/usb/photos", "var/lib/docker/volumes/db/_data/x",
              "home/max"):
        (root / d).mkdir(parents=True)
    (root / "srv" / "app" / "compose.yml").write_text("services: {}\n")
    monkeypatch.setattr(files, "HOST", str(root))
    monkeypatch.setattr(files, "_own_data", None)
    monkeypatch.setattr(config, "get_workspaces", lambda: [str(root)])
    monkeypatch.setattr(ai, "DEFAULT_WORKDIR", str(root))
    monkeypatch.setattr(files, "BACKUP_DIR", tmp_path / "versions")
    trash._sizes.clear()
    return root


# ------------------------------------------------------------- links

def test_deleting_a_link_leaves_what_it_points_to(tree):
    (tree / "srv" / "media").symlink_to(tree / "srv" / "app")
    files.delete(["/srv/media"])
    assert not (tree / "srv" / "media").is_symlink()
    assert (tree / "srv" / "app" / "compose.yml").exists()


def test_renaming_and_moving_a_link_is_about_the_link(tree):
    (tree / "srv" / "a").symlink_to("app")
    files.rename("/srv/a", "b")
    assert (tree / "srv" / "b").is_symlink() and (tree / "srv" / "app").is_dir()
    files.move(["/srv/b"], "/home/max")
    assert (tree / "home" / "max" / "b").is_symlink() and (tree / "srv" / "app").is_dir()


def test_a_broken_link_can_be_deleted(tree):
    (tree / "srv" / "dead").symlink_to("/nowhere")
    files.delete(["/srv/dead"])
    assert not (tree / "srv" / "dead").is_symlink()


def test_absolute_links_are_followed_on_the_server_not_in_the_container(tree):
    (tree / "etc" / "app").symlink_to("/srv/app")
    out = files.read_text("/etc/app/compose.yml")
    assert out["display"] == "/srv/app/compose.yml" and out["content"] == "services: {}\n"
    (tree / "srv" / "up").symlink_to("../../../../../../etc")      # above "/" is still "/"
    assert files.resolve("/srv/up") == str(tree / "etc")


def test_links_in_a_circle_are_an_error_not_a_hang(tree):
    (tree / "srv" / "x").symlink_to("/srv/y")
    (tree / "srv" / "y").symlink_to("/srv/x")
    with pytest.raises(OSError):
        files.resolve("/srv/x/file")


def test_copying_a_link_copies_what_it_shows(tree):
    (tree / "srv" / "link.yml").symlink_to("app/compose.yml")
    files.move(["/srv/link.yml"], "/home/max", copy=True)
    copy = tree / "home" / "max" / "link.yml"
    assert not copy.is_symlink() and copy.read_text() == "services: {}\n"


# ------------------------------------------------------------- uploads

def test_an_interrupted_upload_changes_nothing(tree):
    target = tree / "srv" / "app" / "compose.yml"

    def broken():
        yield b"half"
        raise ConnectionError("gone")
    with pytest.raises(ConnectionError):
        files.save_upload("/srv/app", "compose.yml", broken(), overwrite=True)
    with pytest.raises(ValueError):
        files.save_upload("/srv/app", "compose.yml", [b"half"], overwrite=True, expected=5000)
    assert target.read_text() == "services: {}\n"
    assert [p.name for p in (tree / "srv" / "app").iterdir()] == ["compose.yml"]


def test_an_upload_over_a_file_keeps_its_mode_and_the_old_one(tree):
    target = tree / "srv" / "app" / "run.sh"
    target.write_text("old")
    os.chmod(target, 0o750)
    files.save_upload("/srv/app", "run.sh", [b"new"], overwrite=True, expected=3)
    assert target.read_text() == "new" and stat.S_IMODE(target.stat().st_mode) == 0o750
    old = trash.listing()["items"]
    assert [i["origin"] for i in old] == ["/srv/app/run.sh"]


def test_an_upload_never_replaces_a_folder(tree):
    with pytest.raises(FileExistsError):
        files.save_upload("/srv", "app", [b"x"], overwrite=True)
    assert (tree / "srv" / "app" / "compose.yml").exists()


def test_an_upload_that_cannot_fit_is_refused_up_front(tree):
    with pytest.raises(OSError) as e:
        files.save_upload("/srv", "huge", [], expected=10 ** 18)
    assert e.value.errno == errno.ENOSPC


def test_upload_route_survives_a_lost_connection(tree, monkeypatch):
    """The request ends early: the file keeps its content (it used to be cut)."""
    import asyncio

    from starlette.requests import ClientDisconnect

    from server.routes import files as routes
    target = tree / "srv" / "app" / "compose.yml"

    class Broken:
        headers = {"content-length": "5000"}

        async def stream(self):
            yield b"0123456789"
            raise ClientDisconnect()
    with pytest.raises((ClientDisconnect, Exception)):
        asyncio.run(routes.fs_upload(Broken(), "/srv/app", "compose.yml", True))
    assert target.read_text() == "services: {}\n"


# ------------------------------------------------------------- editing

def test_saving_keeps_the_file_itself(tree):
    """Containers mount single files: a new inode would leave them the old text."""
    f = tree / "srv" / "app" / "compose.yml"
    os.link(f, tree / "srv" / "second-name.yml")
    inode = f.stat().st_ino
    files.write_text("/srv/app/compose.yml", "services: {web: {}}\n")
    assert f.stat().st_ino == inode
    assert (tree / "srv" / "second-name.yml").read_text() == "services: {web: {}}\n"


def test_saving_shorter_text_leaves_no_tail(tree):
    f = tree / "srv" / "app" / "compose.yml"
    files.write_text("/srv/app/compose.yml", "a")
    assert f.read_bytes() == b"a"


def test_a_failed_save_puts_the_old_text_back(tree, monkeypatch):
    f = tree / "srv" / "app" / "compose.yml"
    calls = []
    real_write = os.write

    def flaky(fd, data):
        calls.append(1)
        if len(calls) == 1:
            real_write(fd, bytes(data[:3]))
            raise OSError(errno.EIO, "disk trouble")
        return real_write(fd, data)
    monkeypatch.setattr(files.os, "write", flaky)
    with pytest.raises(OSError):
        files.write_text("/srv/app/compose.yml", "something much longer than before")
    monkeypatch.undo()
    assert f.read_text() == "services: {}\n"


def test_windows_line_ends_and_mark_survive_an_edit(tree):
    f = tree / "srv" / "app" / "win.ini"
    f.write_bytes(b"\xef\xbb\xbf[a]\r\nx=1\r\n")
    files.write_text("/srv/app/win.ini", "[a]\nx=2\n")
    assert f.read_bytes() == b"\xef\xbb\xbf[a]\r\nx=2\r\n"


def test_old_encodings_survive_an_edit(tree):
    f = tree / "srv" / "app" / "old.conf"
    f.write_bytes("name=Müller €\n".encode("cp1252"))
    shown = files.read_text("/srv/app/old.conf")
    assert shown["content"] == "name=Müller €\n" and shown["encoding"] == "cp1252"
    files.write_text("/srv/app/old.conf", "name=Möller €\n")
    assert f.read_bytes() == "name=Möller €\n".encode("cp1252")
    with pytest.raises(ValueError) as e:
        files.write_text("/srv/app/old.conf", "name=→\n")
    assert "→" in str(e.value)
    assert f.read_bytes() == "name=Möller €\n".encode("cp1252")


def test_a_partly_loaded_file_cannot_be_cut_off_by_saving(tree):
    f = tree / "srv" / "app" / "big.log"
    f.write_text("ä" * 300_000)                       # 600 KB, a character across the cap
    part = files.read_text("/srv/app/big.log")
    assert part["truncated"] and "\ufffd" not in part["content"]
    with pytest.raises(ValueError):
        files.write_text("/srv/app/big.log", part["content"])
    whole = files.read_text("/srv/app/big.log", full=True)
    assert not whole["truncated"]
    files.write_text("/srv/app/big.log", whole["content"] + "end", whole=True)
    assert f.read_text() == "ä" * 300_000 + "end"


def test_an_undo_can_be_undone(tree):
    f = tree / "srv" / "app" / "compose.yml"
    saved = files.write_text("/srv/app/compose.yml", "two")
    undone = files.restore_version(saved["version"])
    assert f.read_text() == "services: {}\n"
    files.restore_version(undone["version"])
    assert f.read_text() == "two"


# ------------------------------------------------------------- what stays

def test_drives_dockers_storage_and_own_data_cannot_be_deleted(tree, monkeypatch):
    (tree / "proc" / "1" / "mountinfo").write_text(
        "30 1 8:1 / / rw - ext4 /dev/sda1 rw\n31 30 8:17 / /mnt/usb rw - ext4 /dev/sdb1 rw\n")
    (tree / "srv" / "outer" / "disk").mkdir(parents=True)
    with open(tree / "proc" / "1" / "mountinfo", "a") as fh:
        fh.write("32 30 8:33 / /srv/outer/disk rw - ext4 /dev/sdc1 rw\n")
    monkeypatch.setattr(files, "_own_data", ["/srv/pocketadm/data"])
    (tree / "srv" / "pocketadm" / "data").mkdir(parents=True)
    for path in ("/mnt/usb", "/srv/outer", "/var/lib/docker/volumes", "/var/lib/docker/volumes/db",
                 "/var/lib/docker/volumes/db/_data", "/srv/pocketadm", "/srv/pocketadm/data"):
        for removing in (lambda p: files.delete([p]), lambda p: files.delete([p], to_trash=True),
                         lambda p: files.rename(p, "other")):
            with pytest.raises(PermissionError):
                removing(path)
    files.delete(["/mnt/usb/photos", "/var/lib/docker/volumes/db/_data/x"])
    assert not (tree / "mnt" / "usb" / "photos").exists()


def test_one_refusal_stops_the_whole_selection(tree):
    (tree / "srv" / "note").write_text("x")
    with pytest.raises(PermissionError):
        files.delete(["/srv/note", "/etc"])
    with pytest.raises(PermissionError):
        files.move(["/srv/note", "/etc"], "/home/max")
    assert (tree / "srv" / "note").exists()


def test_a_folder_and_something_in_it_can_be_selected_together(tree):
    out = files.delete(["/srv/app/compose.yml", "/srv/app"])
    assert out["removed"] == ["/srv/app"]


def test_recursive_modes_keep_folders_open(tree):
    (tree / "srv" / "app" / "sub").mkdir()
    files.chmod("/srv/app", "644", recursive=True)
    assert stat.S_IMODE((tree / "srv" / "app" / "sub").stat().st_mode) == 0o755
    assert stat.S_IMODE((tree / "srv" / "app" / "compose.yml").stat().st_mode) == 0o644
    with pytest.raises(PermissionError):
        files.chmod("/etc", "777", recursive=True)


def test_a_failed_move_to_another_drive_keeps_the_source(tree, monkeypatch):
    def other_drive(a, b):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(files.os, "rename", other_drive)

    def fail(*a, **k):
        raise OSError(errno.ENOSPC, "full")
    monkeypatch.setattr(files.shutil, "copystat", fail)
    with pytest.raises(OSError):
        files.move(["/srv/app"], "/home/max")
    assert (tree / "srv" / "app" / "compose.yml").exists()
    assert not (tree / "home" / "max" / "app").exists()


# ------------------------------------------------------------- archives

def test_an_archive_larger_than_the_drive_is_refused(tree, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros", b"\0" * 5_000_000)
    (tree / "srv" / "bomb.zip").write_bytes(buf.getvalue())
    tbuf = io.BytesIO()
    with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
        info = tarfile.TarInfo("zeros")
        info.size = 5_000_000
        tf.addfile(info, io.BytesIO(b"\0" * 5_000_000))
    (tree / "srv" / "bomb.tar.gz").write_bytes(tbuf.getvalue())
    small = os.statvfs_result((4096, 4096, 100_000, 1000, 1000, 0, 0, 0, 0, 255))
    monkeypatch.setattr(files.os, "statvfs", lambda p: small)
    for name in ("bomb.zip", "bomb.tar.gz"):
        with pytest.raises(OSError) as e:
            files.extract(f"/srv/{name}")
        assert e.value.errno == errno.ENOSPC
    assert not (tree / "srv" / "bomb").exists()


def test_a_damaged_archive_says_so(tree):
    (tree / "srv" / "a.zip").write_bytes(b"PK nonsense")
    with pytest.raises(ValueError):
        files.extract("/srv/a.zip")
    assert not (tree / "srv" / "a").exists()


# ------------------------------------------------------------- the trash

def test_trash_and_back(tree):
    out = files.delete(["/srv/app"], to_trash=True)
    assert not (tree / "srv" / "app").exists()
    items = trash.listing()
    assert [(i["name"], i["origin"], i["dir"], i["size"]) for i in items["items"]] == \
        [("app", "/srv/app", True, 13)]
    assert items["items"][0]["expires"] > time.time() + 29 * 86400
    trash.restore(out["trash"])
    assert (tree / "srv" / "app" / "compose.yml").read_text() == "services: {}\n"
    assert trash.listing()["items"] == []


def test_restoring_never_overwrites(tree):
    first = files.delete(["/srv/app/compose.yml"], to_trash=True)["trash"]
    (tree / "srv" / "app" / "compose.yml").write_text("newer")
    second = files.delete(["/srv/app/compose.yml"], to_trash=True)["trash"]
    assert first != second
    (tree / "srv" / "app" / "compose.yml").write_text("newest")
    names = [r["display"] for r in trash.restore(first + second)["restored"]]
    assert names == ["/srv/app/compose (restored).yml", "/srv/app/compose (restored 2).yml"]
    assert (tree / "srv" / "app" / "compose.yml").read_text() == "newest"


def test_restoring_brings_a_missing_folder_back(tree):
    ids = files.delete(["/srv/app/compose.yml"], to_trash=True)["trash"]
    files.delete(["/srv/app"])
    trash.restore(ids)
    assert (tree / "srv" / "app" / "compose.yml").exists()


def test_ids_only_reach_into_the_trash(tree):
    files.delete(["/srv/app/compose.yml"], to_trash=True)
    base = "/root/.local/share/Trash/files/"
    for bad in ("/etc/passwd", "/srv/app", base, base + "..", base + "../info", base + "nope"):
        for act in (trash.restore, trash.empty):
            with pytest.raises((FileNotFoundError, PermissionError)):
                act([bad])


def test_trash_is_emptied_for_good_and_after_a_month(tree):
    files.delete(["/srv/app/compose.yml"], to_trash=True)
    assert trash.purge() == 0
    assert trash.purge(time.time() + 31 * 86400) == 1
    files.delete(["/srv/app"], to_trash=True)
    assert trash.empty()["removed"] == 1
    assert trash.listing()["items"] == []


def test_what_others_threw_away_is_never_purged(tree):
    files.delete(["/srv/app/compose.yml"], to_trash=True)
    info = tree / "root/.local/share/Trash/info/other.trashinfo"
    info.write_text("[Trash Info]\nPath=/srv/other\nDeletionDate=2020-01-01T00:00:00\n")
    (tree / "root/.local/share/Trash/files/other").write_text("x")
    trash.purge(time.time() + 31 * 86400)
    assert [i["name"] for i in trash.listing()["items"]] == ["other"]


def test_a_planted_trash_folder_is_not_used(tree):
    (tree / "root" / ".local" / "share").mkdir(parents=True)
    (tree / "root" / ".local" / "share" / "Trash").symlink_to(tree / "home" / "max")
    with pytest.raises(trash.Unavailable):
        files.delete(["/srv/app"], to_trash=True)
    assert (tree / "srv" / "app").exists() and not list((tree / "home" / "max").iterdir())


def test_the_trash_shows_only_what_may_be_browsed(tree, monkeypatch):
    ids = files.delete(["/etc", "/srv/app"][1:], to_trash=True)["trash"]
    monkeypatch.setattr(config, "get_workspaces", lambda: [str(tree / "home")])
    monkeypatch.setattr(ai, "DEFAULT_WORKDIR", str(tree / "home"))
    assert trash.listing()["items"] == []
    with pytest.raises(PermissionError):
        trash.restore(ids)


def test_delete_route_offers_a_way_out_without_a_trash(tree, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from server.routes import files as routes

    def none(path):
        raise trash.Unavailable(errno.EROFS, "this drive cannot keep a trash")
    monkeypatch.setattr(trash, "put", none)
    with pytest.raises(HTTPException) as e:
        asyncio.run(routes.fs_delete(routes.DeleteBody(paths=["/srv/app"], trash=True)))
    assert e.value.status_code == 409 and e.value.headers["X-PocketADM-Code"] == "no-trash"
    asyncio.run(routes.fs_delete(routes.DeleteBody(paths=["/srv/app"])))       # older clients
    assert not (tree / "srv" / "app").exists()


def test_a_link_opens_one_file_and_ends_with_the_sign_in(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from server import auth, config, devices, main
    monkeypatch.setattr(config, "get_workspaces", lambda: [str(tmp_path)])
    (tmp_path / "film.txt").write_text("0123456789")
    (tmp_path / "other.txt").write_text("secret")
    c = TestClient(main.app)
    sid = devices.add("Firefox", "10.0.0.1", "password")
    h = {"Authorization": "Bearer " + auth.issue_token(sid=sid)}
    url = c.post("/api/fs/link", json={"path": str(tmp_path / "film.txt")}, headers=h).json()["url"]
    assert c.get(url).text == "0123456789"
    part = c.get(url, headers={"Range": "bytes=2-4"})           # jumping in a video
    assert part.status_code == 206 and part.text == "234"
    assert c.get(url + "&path=" + str(tmp_path / "other.txt")).text == "0123456789"
    assert c.get("/api/fs/open?ticket=guess").status_code == 403
    assert c.post("/api/fs/link", json={"path": str(tmp_path / "gone")}, headers=h).status_code == 404
    assert c.post("/api/fs/link", json={"path": str(tmp_path / "film.txt")}).status_code == 401
    devices.end(sid)
    assert c.get(url).status_code == 403
