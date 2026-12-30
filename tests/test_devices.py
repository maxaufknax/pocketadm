"""Sign-ins: one per device, each can be ended by itself; a code works once; the
limiter sees the visitor, not the reverse proxy."""
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import audit, auth, config, devices, main, push, reports

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) Version/18.2 Mobile/15E148 Safari/604.1"


@pytest.fixture
def fresh(tmp_path, monkeypatch, clean_settings):
    monkeypatch.setattr(config, "DEMO", False)
    monkeypatch.setattr(config, "save_settings", lambda s: None)
    monkeypatch.setattr(devices, "FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(devices, "_state", None)
    monkeypatch.setattr(devices, "_saved", 0.0)
    monkeypatch.setattr(devices, "_sockets", {})
    monkeypatch.setattr(push, "DEVICES_FILE", tmp_path / "push.json")
    monkeypatch.setattr(auth, "_PW_FILE", tmp_path / "admin.pw")
    monkeypatch.setattr(auth, "_RL_FILE", tmp_path / "attempts.json")
    monkeypatch.setattr(auth, "_failed", {})
    monkeypatch.setattr(audit, "LOG_FILE", tmp_path / "audit.jsonl")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    auth._store_password("correct horse")
    return tmp_path


@pytest.fixture
def client(fresh):
    return TestClient(main.app)


def login(client, agent=IPHONE, **body):
    r = client.post("/api/login", json={"password": "correct horse", **body}, headers={"User-Agent": agent})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"], "User-Agent": agent}


# ------------------------------------------------------------- devices

@pytest.mark.parametrize("agent,name,kind", [
    (IPHONE, "Safari on iPhone", "phone"),
    ("PocketADM/71 CFNetwork/1568 Darwin/24.2", "PocketADM app", "phone"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36 Edg/131.0", "Edge on Windows", "computer"),
    ("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0", "Firefox on Linux", "computer"),
    ("curl/8.5.0", "curl", "computer"), ("", "Unknown device", "computer")])
def test_devices_have_names_people_recognise(agent, name, kind):
    assert devices.describe(agent) == (name, kind)


def test_each_sign_in_is_listed_and_can_be_ended_alone(client):
    phone, laptop = login(client), login(client, "Mozilla/5.0 (Macintosh) Firefox/133.0", device="Work laptop")
    seen = client.get("/api/devices", headers=laptop).json()["devices"]
    assert [(d["name"], d["current"]) for d in seen] == [("Work laptop", True), ("Safari on iPhone", False)]
    assert client.delete(f"/api/devices/{seen[1]['id']}", headers=laptop).status_code == 200
    assert client.get("/api/devices", headers=phone).status_code == 401
    assert client.get("/api/devices", headers=laptop).status_code == 200
    r = client.delete(f"/api/devices/{seen[1]['id']}", headers=laptop)
    assert r.status_code == 404 and "no longer" in r.json()["detail"]


def test_an_ended_device_loses_its_open_connection_and_notifications(client):
    phone, laptop = login(client), login(client, "Firefox")
    client.post("/api/push/devices", headers=phone, json={"relay_id": "r" * 40, "name": "iPhone"})
    listed = {d["name"]: d for d in client.get("/api/devices", headers=laptop).json()["devices"]}
    assert listed["Safari on iPhone"]["push"] and not listed["Firefox"]["push"]
    ticket = client.post("/api/ws/ticket", headers=phone).json()["ticket"]
    with client.websocket_connect(f"/ws/chat?ticket={ticket}") as ws:
        client.delete(f"/api/devices/{listed['Safari on iPhone']['id']}", headers=laptop)
        with pytest.raises(WebSocketDisconnect) as gone:
            while True:
                ws.receive_text()
        assert gone.value.code == 4401
    assert push.registered() == []


def test_signing_out_ends_the_token_itself(client):
    phone = login(client)
    assert client.post("/api/logout", headers=phone).status_code == 200
    assert client.get("/api/devices", headers=phone).status_code == 401


def test_others_out_keeps_the_caller(client):
    phone, laptop = login(client), login(client, "Firefox")
    token = client.post("/api/settings/sessions/revoke", headers=laptop).json()["token"]
    assert client.get("/api/devices", headers=phone).status_code == 401
    mine = client.get("/api/devices", headers={"Authorization": "Bearer " + token}).json()["devices"]
    assert [d["name"] for d in mine] == ["Firefox"] and mine[0]["current"]


def test_a_new_password_signs_the_others_out(client):
    phone, laptop = login(client), login(client, "Firefox")
    r = client.post("/api/settings/password", headers=laptop,
                    json={"current": "correct horse", "new": "battery staple"})
    assert client.get("/api/devices", headers=phone).status_code == 401
    assert client.get("/api/devices", headers={"Authorization": "Bearer " + r.json()["token"]}).status_code == 200


def test_the_password_from_the_environment_says_where_to_change_it(client, monkeypatch):
    laptop = login(client)
    monkeypatch.setenv("ADMIN_PASSWORD", "x")
    r = client.post("/api/settings/password", headers=laptop,
                    json={"current": "correct horse", "new": "battery staple"})
    assert r.status_code == 400 and "ADMIN_PASSWORD" in r.json()["detail"]


def test_tokens_from_older_versions_keep_working_and_can_be_ended(client):
    old = {"Authorization": "Bearer " + auth.issue_token(), "User-Agent": IPHONE}
    seen = client.get("/api/devices", headers=old).json()["devices"]
    assert [(d["name"], d["current"]) for d in seen] == [("Safari on iPhone", True)]
    assert client.delete(f"/api/devices/{seen[0]['id']}", headers=old).status_code == 200
    assert client.get("/api/devices", headers=old).status_code == 401


def test_a_device_stays_signed_in_while_it_is_used(fresh, monkeypatch):
    sid = devices.add(IPHONE, "1.2.3.4", "password")
    token = auth.issue_token(sid=sid)
    real, days = time.time, 0
    monkeypatch.setattr(time, "time", lambda: real() + days * 86400)
    for days in (25, 50, 75):                       # past the token's own 30 days
        assert auth.read_token(token), days
        devices.seen(auth.read_token(token))
    days = 106                                      # a month without a request
    assert auth.read_token(token) is None


def test_nothing_lasts_longer_than_a_year(fresh, monkeypatch):
    sid = devices.add(IPHONE, "1.2.3.4", "password")
    token = auth.issue_token(sid=sid)
    devices._load()["devices"][sid].update(created=time.time() - 366 * 86400, last=time.time())
    assert auth.read_token(token) is None


def test_losing_the_list_signs_devices_out_instead_of_in(fresh):
    token = auth.issue_token(sid=devices.add(IPHONE, "1.2.3.4", "password"))
    assert auth.check_token(token)
    devices._state = {"devices": {}, "ended": {}}
    assert not auth.check_token(token)


def test_the_command_lines_tokens_are_no_device(client):
    own = {"Authorization": "Bearer " + auth.issue_token(ttl=120)}
    assert client.get("/api/devices", headers=own).json()["devices"] == []


def test_a_new_sign_in_is_announced(client, monkeypatch):
    told = []
    monkeypatch.setattr(push, "notify", lambda title, body, **k: told.append((title, body, k["importance"])))
    login(client)
    assert told[0][0] == "New sign-in" and "Safari on iPhone" in told[0][1] and told[0][2] == "important"


# ------------------------------------------------------------- one-time codes

def test_a_code_signs_in_once(client):
    secret = auth.new_totp_secret()
    config.settings["totp_secret"] = secret
    code = auth._totp_code(secret, time.time())
    login(client, totp=code)
    r = client.post("/api/login", json={"password": "correct horse", "totp": code})
    assert r.status_code == 401 and r.json()["totp"] and "already used" in r.json()["detail"]
    earlier = auth._totp_code(secret, time.time() - 30)
    assert auth.check_totp(earlier) in ("used", "wrong") and auth.check_totp("000") == "wrong"


# ------------------------------------------------------------- who is asking

def request(peer, forwarded=""):
    return SimpleNamespace(client=SimpleNamespace(host=peer),
                           headers={"x-forwarded-for": forwarded} if forwarded else {})


@pytest.mark.parametrize("peer,forwarded,who", [
    ("203.0.113.5", "", "203.0.113.5"),
    ("203.0.113.5", "8.8.8.8", "203.0.113.5"),                         # a stranger's claim
    ("172.18.0.4", "198.51.100.7", "198.51.100.7"),
    ("172.18.0.4", "8.8.8.8, 198.51.100.7", "198.51.100.7"),           # claimed, then seen
    ("172.18.0.4", "198.51.100.7, 10.0.0.2", "198.51.100.7"),          # two proxies
    ("172.18.0.4", "192.168.1.30", "192.168.1.30"),
    ("172.18.0.4", "nonsense", "172.18.0.4"), ("127.0.0.1", "2001:db8::1, ::1", "2001:db8::1")])
def test_the_visitor_behind_a_proxy(peer, forwarded, who):
    # documentation ranges count as private in Python; treat them as public here
    real = auth._local
    auth._local = lambda ip: real(ip) and not ip.startswith(("203.0.113.", "198.51.100.", "2001:db8:"))
    try:
        assert auth.client_ip(request(peer, forwarded)) == who
    finally:
        auth._local = real


def test_one_guesser_does_not_lock_the_owner_out(fresh):
    stranger, owner = request("172.18.0.4", "8.8.4.4"), request("172.18.0.4", "9.9.9.9")
    for _ in range(auth.SOFT_MAX):
        auth.failed(stranger)
    with pytest.raises(HTTPException) as e:
        auth.limit(stranger)
    assert "minutes" in e.value.detail and int(e.value.headers["Retry-After"]) > 0
    assert auth.limit(owner) == "9.9.9.9"


def test_made_up_addresses_do_not_buy_endless_guesses(fresh):
    with pytest.raises(HTTPException):
        for i in range(500):
            asking = request("192.168.1.66", f"8.8.{i // 250}.{i % 250}")
            auth.limit(asking)
            auth.failed(asking)
    assert i == auth.VIA_MAX


def test_signing_in_forgives_typos(client):
    for _ in range(auth.SOFT_MAX - 1):
        client.post("/api/login", json={"password": "typo"})
    login(client)
    for _ in range(auth.SOFT_MAX - 1):
        assert client.post("/api/login", json={"password": "typo"}).status_code == 401


# ------------------------------------------------------------- what the health check says

def test_failed_sign_ins_show_up_in_the_health_check(fresh):
    import asyncio
    for _ in range(12):
        audit.record("login_failed", target="1.2.3.4", status="warn")
    checks = {c["id"]: c for c in asyncio.run(reports.check_app_security())}
    assert checks["app-logins"]["status"] == "warn" and "12 failed" in checks["app-logins"]["summary"]


def ssh(tmp_path, main_file, **drop_ins):
    d = tmp_path / "etc" / "ssh" / "sshd_config.d"
    d.mkdir(parents=True)
    (tmp_path / "etc" / "ssh" / "sshd_config").write_text(main_file)
    for name, text in drop_ins.items():
        (d / f"{name}.conf").write_text(text)
    return reports.sshd_settings(str(tmp_path))


INCLUDE = "Include /etc/ssh/sshd_config.d/*.conf\n"


def test_the_first_value_counts_and_drop_ins_come_first(tmp_path):
    info = ssh(tmp_path, INCLUDE + "PasswordAuthentication no\n", a50_cloud="PasswordAuthentication yes\n")
    assert info["values"]["passwordauthentication"] == "yes" and info["drop_ins"]
    assert "sshd_config.d/00-" in reports._sshd_fix(info, "PasswordAuthentication no")


def test_an_include_at_the_end_changes_nothing(tmp_path):
    info = ssh(tmp_path, "PasswordAuthentication no\n" + INCLUDE, a="PasswordAuthentication yes\n")
    assert info["values"]["passwordauthentication"] == "no" and not info["drop_ins"]
    assert "sed -i '1i " in reports._sshd_fix(info, "PermitRootLogin no")


def test_match_blocks_are_no_general_setting(tmp_path):
    info = ssh(tmp_path, "#PasswordAuthentication yes\nPasswordAuthentication no\n"
                         "Match User guest\n  PasswordAuthentication yes\n  PermitRootLogin yes\n")
    assert info["values"] == {"passwordauthentication": "no"} and info["match_passwords"] == "User guest"
