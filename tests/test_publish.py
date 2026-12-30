"""An app's own address: what is accepted as one, how the proxy gets to the
app, and that a failure leaves nothing behind."""
import asyncio
import functools

import pytest

from server import config, hostnet, publish


def run(test):
    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        asyncio.run(test(*args, **kwargs))
    return wrapper


@pytest.mark.parametrize("text, domain", [
    ("cloud.example.com", "cloud.example.com"), (" https://Cloud.Example.com:443/login ", "cloud.example.com"),
    ("bücher.example", "xn--bcher-kva.example")])
def test_domains_are_understood(text, domain):
    assert publish.clean_domain(text) == domain


@pytest.mark.parametrize("bad", ["", "localhost", "a b.example.com", "x.com {\n respond", "../../etc", "-a.example.com",
                                 "example.com;", "*.example.com", "192.168.1.5", "a" * 300 + ".com"])
def test_anything_else_is_refused(bad):
    with pytest.raises(ValueError):
        publish.clean_domain(bad)


def test_a_wildcard_certificate_covers_one_level():
    assert publish._covers(["*.example.com"], "a.example.com") and publish._covers(["example.com"], "example.com")
    assert not publish._covers(["*.example.com"], "a.b.example.com") and not publish._covers(["*.example.com"], "example.com")


@pytest.fixture()
def server(monkeypatch, tmp_path):
    """Containers as name -> (network mode, networks), and what is asked of Docker."""
    class Server:
        nets = {"proxy": ("web", {"web": {"Gateway": "172.18.0.1"}}), "wiki": ("wiki_default", {"wiki_default": {}})}
        calls, listed, broken = [], [], False

    async def networks(name):
        return Server.nets[name]

    async def call(method, path, what, ok=(), **kwargs):
        Server.calls.append((path, (kwargs.get("json") or {}).get("Container")))
        if path.endswith("/connect"):
            Server.nets[kwargs["json"]["Container"]][1][path.split("/")[2]] = {}

    async def leave(network, container):
        Server.calls.append(("leave " + network, container))
        Server.nets[container][1].pop(network, None)

    async def containers(all_=True):
        return Server.listed

    async def the_proxy():
        return {"kind": "npm", "container": "proxy", "needs": ""}

    async def add(p, domain, host, port, log):
        if Server.broken:
            raise RuntimeError("no certificate")
        return {"npm_id": 1}

    async def nothing(*args):
        return None

    async def target(name):
        if name not in Server.nets:
            raise ValueError("gone")
        return {"container": name}
    Server.nets = {k: (m, dict(n)) for k, (m, n) in Server.nets.items()}
    Server.calls, Server.listed, Server.broken = [], [], False
    monkeypatch.setattr(publish, "FILE", tmp_path / "published.json")
    for name, value in {"_networks": networks, "_leave": leave, "proxy": the_proxy, "_npm_publish": add, "target": target,
                        "_wait_until_it_answers": nothing}.items():
        monkeypatch.setattr(publish, name, value)
    monkeypatch.setattr(publish.recreate, "_call", call)
    monkeypatch.setattr(publish.dockerapi, "list_containers", containers)
    return Server


@run
async def test_the_app_joins_the_proxys_network_only_if_needed(server):
    assert await publish.connect("proxy", "wiki", 80) == ("wiki", 80, "web")
    assert server.calls == [("/networks/web/connect", "wiki")]
    assert await publish.connect("proxy", "wiki", 80) == ("wiki", 80, "")
    server.nets["tv"] = ("host", {"host": {}})
    assert await publish.connect("proxy", "tv", 8096) == ("172.18.0.1", 8096, "")


@run
async def test_a_proxy_in_dockers_default_network_gets_one_with_names(server):
    server.nets["proxy"] = ("bridge", {"bridge": {}})
    assert await publish.connect("proxy", "wiki", 80) == ("wiki", 80, publish.NETWORK)
    assert [c for _, c in server.calls if c] == ["proxy", "wiki"]


@run
async def test_a_proxy_on_the_servers_own_network_needs_a_port(server):
    server.nets["proxy"] = ("host", {})
    with pytest.raises(ValueError, match="published port"):
        await publish.connect("proxy", "wiki", 80)
    server.listed = [{"name": "wiki", "ports": [{"private": 80, "public": 8080}]}]
    assert await publish.connect("proxy", "wiki", 80) == ("127.0.0.1", 8080, "")


@run
async def test_a_failure_leaves_nothing_behind(server):
    server.broken = True
    with pytest.raises(RuntimeError):
        await publish.publish("wiki.example.com", "wiki", 80, lambda line: None)
    assert publish.records() == [] and "web" not in server.nets["wiki"][1]


@run
async def test_a_lost_link_is_put_back(server):
    await publish.publish("wiki.example.com", "wiki", 80, lambda line: None)
    with pytest.raises(ValueError, match="already"):
        await publish.publish("wiki.example.com", "wiki", 80, lambda line: None)
    server.nets["wiki"][1].pop("web")                   # created anew by compose
    server.listed = [{"name": "wiki"}, {"name": "proxy"}]
    await publish.heal()
    assert "web" in server.nets["wiki"][1]


@run
async def test_removing_after_the_proxy_changed(server, monkeypatch):
    await publish.publish("wiki.example.com", "wiki", 80, lambda line: None)

    async def another():
        return {"kind": "caddy", "container": "caddy", "needs": ""}
    monkeypatch.setattr(publish, "proxy", another)
    server.listed = [{"name": "proxy", "image": "jc21/nginx-proxy-manager:2"}]      # stopped, and would bring it back
    with pytest.raises(ValueError, match="stopped"):
        await publish.remove("wiki.example.com")
    server.listed = []
    await publish.remove("wiki.example.com")
    assert publish.records() == [] and "web" not in server.nets["wiki"][1]


@run
async def test_dns_in_plain_words(monkeypatch):
    dns = {"new.example.com": [], "here.example.com": ["203.0.113.9"], "there.example.com": ["198.51.100.1"]}

    async def nothing(*args):
        return []
    monkeypatch.setattr(publish, "_resolve", lambda d: dns[d])
    monkeypatch.setattr(publish.home, "domains", nothing)
    monkeypatch.setattr(publish.dockerapi, "list_containers", nothing)
    monkeypatch.setattr(hostnet, "public_ipv6", lambda: [])
    monkeypatch.setattr(hostnet, "public_ipv4", lambda: "203.0.113.9")
    new, here, there = [await publish.check(d) for d in dns]
    assert not new["resolves"] and "203.0.113.9" in new["text"]
    assert here["ok"] is True and there["ok"] is False and "198.51.100.1" in there["text"]
    monkeypatch.setattr(hostnet, "public_ipv4", lambda: "")
    assert (await publish.check("there.example.com"))["ok"] is None         # at home we cannot know


@run
async def test_secrets_go_to_the_proxy_unseen(monkeypatch):
    seen = {}

    async def fake_exec(container, *cmd, stdin=None, timeout=0):
        seen.update(cmd=cmd, stdin=stdin.decode())
        return 0, '{"error":{"message":"Token has expired"}}\n401'
    monkeypatch.setattr(publish, "_exec", fake_exec)
    monkeypatch.setattr(config, "settings", {"npm": {"token": "geheim"}})
    with pytest.raises(publish.SignIn):
        await publish._npm("npm", "POST", "/x", {"a": 'quote " and \\ and\nline'})
    assert "npm" not in config.settings             # so the app asks for the sign-in again
    assert "geheim" not in " ".join(seen["cmd"]) and "geheim" in seen["stdin"]
    assert len([line for line in seen["stdin"].splitlines() if line.startswith("data")]) == 1


def test_public_addresses_without_the_daily_ones(monkeypatch):
    rows = ("20010db8000000000000000000000001 02 40 00 80 eth0\n"       # documentation range: not global
            "2a00145040010001000000000000200e 02 40 00 80 eth0\n"
            "2a001450400100010000000000009999 02 40 00 01 eth0\n"        # temporary
            "fe800000000000000000000000000001 02 40 20 80 eth0\n")
    monkeypatch.setattr(hostnet, "_proc", lambda name: rows)
    assert hostnet.public_ipv6() == ["2a00:1450:4001:1::200e"]
