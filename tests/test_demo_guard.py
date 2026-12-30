"""Demo-guard middleware: a demo instance is a read-only public playground.

In demo mode every state-changing HTTP method must be blocked with 403, except
a tiny allow-list (login, marking notifications seen). Non-demo instances must
let those same requests through to the normal auth/handler path. The guard reads
``config.DEMO`` per-request, so we flip it with monkeypatch rather than
re-importing the whole app.
"""
import pytest
from starlette.testclient import TestClient

from server import config, main


@pytest.fixture
def client():
    return TestClient(main.app)


# --------------------------------------------------------------- demo mode on

def test_demo_blocks_post(monkeypatch, client):
    monkeypatch.setattr(config, "DEMO", True)
    r = client.post("/api/settings/ai", json={})
    assert r.status_code == 403
    assert "read-only" in r.json()["detail"].lower()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_demo_blocks_all_mutating_methods(monkeypatch, client, method):
    monkeypatch.setattr(config, "DEMO", True)
    r = client.request(method, "/api/settings/ai")
    assert r.status_code == 403


def test_demo_allows_get(monkeypatch, client):
    monkeypatch.setattr(config, "DEMO", True)
    # GET is never blocked by the guard; /api/info is public and always 200.
    r = client.get("/api/info")
    assert r.status_code == 200
    assert r.json().get("demo") is True


def test_demo_allowlist_lets_login_through(monkeypatch, client):
    monkeypatch.setattr(config, "DEMO", True)
    # /api/login is on the allow-list: the guard must NOT 403 it. It still runs
    # the real handler (which rejects a bad password), so anything-but-403 proves
    # the guard let it pass.
    r = client.post("/api/login", json={"password": "definitely-wrong"})
    assert r.status_code != 403


# -------------------------------------------------------------- demo mode off

def test_non_demo_does_not_block_mutations(monkeypatch, client):
    monkeypatch.setattr(config, "DEMO", False)
    # A normal instance must not 403 on method alone; without a token the request
    # reaches auth and comes back 401 — never a demo-403.
    r = client.post("/api/settings/ai", json={})
    assert r.status_code == 401
    assert r.status_code != 403


def test_demo_refuses_every_writing_route(monkeypatch, client):
    """Whatever is added to the API later is covered too. No token is sent, so a
    hole would show as 401 here and never reach a handler."""
    from fastapi.openapi.utils import get_openapi
    monkeypatch.setattr(config, "DEMO", True)
    spec = get_openapi(title="t", version="1", routes=main.app.routes)
    writes = [(m.upper(), p) for p, ops in spec["paths"].items() for m in ops
              if m in ("post", "put", "patch", "delete") and p not in main.DEMO_ALLOW]
    assert len(writes) > 100
    open_ = [w for w in writes if client.request(*w).status_code != 403]
    assert open_ == []


def test_demo_keeps_no_visitor_in_the_logs(monkeypatch, tmp_path):
    from server import activity, audit, demodata
    monkeypatch.setattr(audit, "LOG_FILE", tmp_path / "audit.jsonl")
    monkeypatch.setattr(activity, "FILE", tmp_path / "activity.jsonl")
    monkeypatch.setattr(activity, "EVENTS", type(activity.EVENTS)(maxlen=50))
    # what an older version left behind
    audit.record("login", target="198.51.100.77", detail="a visitor")
    activity.push("system", "x", "sample", source="demo")
    assert "198.51.100.77" in audit.LOG_FILE.read_text() + activity.FILE.read_text()

    monkeypatch.setattr(config, "DEMO", True)
    demodata.seed_audit()
    audit.record("login", target="198.51.100.78", detail="another visitor")
    left = audit.LOG_FILE.read_text() + activity.FILE.read_text() + str(list(activity.EVENTS))
    assert "198.51.100" not in left and "sample" in left
    assert audit.recent()["events"][0]["action"] == "watch_run"
