"""State files: a crash in the middle of a write must never read as "no settings"."""
import json
import os
import stat

import pytest

from server import ai, backups, config, store


def test_a_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    f = tmp_path / "state.json"
    store.write_json(f, {"a": 1})

    def full_disk(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "fsync", full_disk)
    with pytest.raises(OSError):
        store.write_json(f, {"a": 2})
    monkeypatch.undo()
    assert store.read_json(f) == {"a": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]      # no litter


def test_state_files_are_private(tmp_path):
    f = tmp_path / "state.json"
    store.write_json(f, {})
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_a_value_that_cannot_be_written_costs_nothing(tmp_path):
    f = tmp_path / "state.json"
    store.write_json(f, {"a": 1})
    with pytest.raises(TypeError):
        store.write_json(f, {"a": object()})
    assert store.read_json(f) == {"a": 1}


def test_torn_file_falls_back_to_the_last_good_version(tmp_path):
    f = tmp_path / "settings.json"
    store.write_json(f, {"totp": "on", "n": 1}, backup=True)
    store.write_json(f, {"totp": "on", "n": 2}, backup=True)
    f.write_text('{"totp": "o')
    assert store.read_json(f, {}, backup=True, strict=True) == {"totp": "on", "n": 1}
    assert json.loads(f.read_text())["totp"] == "on"                  # repaired in place
    assert [p for p in tmp_path.iterdir() if ".damaged-" in p.name]   # the torn one is kept


def test_damage_never_overwrites_the_backup(tmp_path):
    f = tmp_path / "settings.json"
    store.write_json(f, {"n": 1}, backup=True)
    store.write_json(f, {"n": 2}, backup=True)
    f.write_text("{")
    store.write_json(f, {"n": 3}, backup=True)
    assert json.loads(store.backup_path(f).read_text()) == {"n": 1}


def test_deleting_the_file_is_a_reset_not_damage(tmp_path):
    f = tmp_path / "settings.json"
    store.write_json(f, {"n": 1}, backup=True)
    store.write_json(f, {"n": 2}, backup=True)
    f.unlink()
    assert store.read_json(f, {}, backup=True, strict=True) == {}


def test_settings_damaged_beyond_repair_stop_the_server(tmp_path, monkeypatch):
    """Starting with empty settings would switch two-factor sign-in off."""
    f = tmp_path / "settings.json"
    f.write_text('{"totp_secret": "ABC')
    monkeypatch.setattr(config, "_SETTINGS_FILE", f)
    with pytest.raises((SystemExit, store.Damaged)):
        config._load_settings()
    assert f.read_text() == '{"totp_secret": "ABC'


def test_copies_of_credentials_are_as_protected_as_the_originals(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    for name in ("settings.json", "settings.json.bak", "settings.json.damaged-1790000000",
                 ".settings.json.ab12cd34.tmp", "sessions.json"):
        assert ai.is_protected_path(tmp_path / name), name
    assert not ai.is_protected_path(tmp_path / "metrics.json")


def test_backup_archive_leaves_leftovers_out(monkeypatch, tmp_path):
    import io
    import tarfile
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    for name in ("settings.json", "settings.json.bak", "settings.json.damaged-1", ".chat.json.ab.tmp"):
        (tmp_path / name).write_text("{}")
    _, raw = backups.export_archive()
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        assert tar.getnames() == ["settings.json"]
