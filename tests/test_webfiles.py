"""The web app loads fast and is never out of date."""
import gzip

from starlette.testclient import TestClient

from server import config, main


def test_big_files_travel_compressed_and_revalidate(clean_settings):
    c = TestClient(main.app)
    r = c.get("/app.js", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and r.headers["cache-control"] == "no-cache"
    assert int(r.headers["content-length"]) < len(r.content) / 3
    assert r.content == (config.WEB_DIR / "app.js").read_bytes()
    again = c.get("/app.js", headers={"Accept-Encoding": "gzip", "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and not again.content
    plain = c.get("/app.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.headers["etag"] != r.headers["etag"]
    assert plain.content == r.content


def test_a_changed_file_is_packed_again(tmp_path):
    from server.webfiles import _pack
    f = tmp_path / "a.js"
    f.write_text("one" * 1000)
    first = _pack(str(f), f.stat())
    f.write_text("two!" * 1000)
    assert gzip.decompress(_pack(str(f), f.stat())) == b"two!" * 1000 != gzip.decompress(first)


def test_errors_say_what_was_not_found(clean_settings):
    from server import auth
    c = TestClient(main.app)
    h = {"Authorization": "Bearer " + auth.issue_token(ttl=60)}
    r = c.delete("/api/snapshots/nope", headers=h)
    assert r.status_code == 404 and r.json()["detail"] == "no such snapshot"
    assert c.get("/some/page").headers["content-type"].startswith("text/html")
