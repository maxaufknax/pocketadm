"""Managing chats from the phone: pin, search, delete several, export."""
import pytest

from server import chats, config


@pytest.fixture
def tmp_chats(tmp_path, monkeypatch):
    monkeypatch.setattr(chats, "CHATS_DIR", tmp_path)
    monkeypatch.setattr(config, "DEMO", False)
    return tmp_path


def _chat(title, *texts):
    c = chats.create()
    c["title"] = title
    for i, t in enumerate(texts):
        c["messages"].append({"role": "user" if i % 2 == 0 else "assistant", "content": t})
    chats.save(c)
    return c


def test_pinned_first_and_preview(tmp_chats):
    a = _chat("Disk full", "Why is the disk full?", "The Docker images take 10 GB.")
    b = _chat("Nextcloud slow", "Nextcloud is slow", "Redis was missing.")
    assert chats.list_chats()[0]["id"] == b["id"]          # newest first
    assert chats.set_pinned(a["id"], True)
    rows = chats.list_chats()
    assert rows[0]["id"] == a["id"] and rows[0]["pinned"]
    assert rows[0]["preview"] == "The Docker images take 10 GB."
    assert rows[0]["message_count"] == 2


def test_search_finds_text_inside_messages(tmp_chats):
    _chat("Disk full", "Why is the disk full?", "The Docker images take 10 GB.")
    _chat("Nextcloud slow", "Nextcloud is slow", "Redis was missing in the config.")
    rows = chats.list_chats("redis")
    assert [r["title"] for r in rows] == ["Nextcloud slow"]
    assert "Redis was missing" in rows[0]["snippet"]
    assert [r["title"] for r in chats.list_chats("disk")] == ["Disk full"]


def test_title_from_strips_markdown(tmp_chats):
    """The first message may be markdown; a title shows plain words."""
    t = chats.title_from("**Warum** ist die Platte voll? `docker df` sagt 90 %")
    assert t == "Warum ist die Platte voll? docker df sagt 90 %"
    assert chats.title_from("## Backup fehlgeschlagen\n\n- *lief um 3 Uhr*") \
        == "Backup fehlgeschlagen lief um 3 Uhr"
    assert chats.title_from("[Die Nextcloud](https://x.example) ist **langsam**") \
        == "Die Nextcloud ist langsam"
    assert chats.title_from("```bash\ndocker ps\n```") == "docker ps"
    assert chats.title_from("") == chats.DEFAULT_TITLE
    long = chats.title_from("*" + "x" * 80 + "*")
    assert long.endswith("…") and "*" not in long


def test_pin_and_rename_do_not_reorder_by_time(tmp_chats):
    a = _chat("first", "x")
    b = _chat("second", "y")
    before = chats.load(a["id"])["updated"]
    chats.rename(a["id"], "renamed")
    assert chats.load(a["id"])["updated"] == before
    assert chats.list_chats()[0]["id"] == b["id"]


def test_export_markdown(tmp_chats):
    c = _chat("Logs", "Show me the logs")
    c["messages"].append({"role": "assistant", "content": "Checking.",
                          "tool_calls": [{"id": "t1", "name": "run_command",
                                          "args": {"command": "docker logs web"}}]})
    c["messages"].append({"role": "tool", "tool_call_id": "t1", "content": "ERROR boom"})
    chats.save(c)
    md = chats.export_markdown(c["id"])
    assert md.startswith("# Logs\n")
    assert "**You:**" in md and "`run_command` docker logs web" in md and "ERROR boom" in md
    assert chats.export_markdown("doesnotexist") is None


# ------------------------------------------------- chats that are open somewhere

@pytest.fixture
def manager(tmp_chats, monkeypatch, clean_settings):
    from server import sessions
    monkeypatch.setattr(sessions.manager, "_sessions", {})
    return sessions.manager


def test_pinning_an_open_chat_survives_its_next_message(manager):
    chat = _chat("Disk", "hi", "hello")
    session = manager.open(chat["id"])
    assert chats.set_pinned(chat["id"], True) and chats.set_archived(chat["id"], True)
    session.messages.append({"role": "user", "content": "more"})
    session._persist()
    row = chats.list_chats()[0]
    assert row["pinned"] and row["archived"] and row["message_count"] == 3


def test_a_deleted_chat_stays_deleted(manager):
    import asyncio

    chat = _chat("Disk", "hi", "hello")
    session = manager.open(chat["id"])

    class Phone:
        got = []

        async def send_text(self, text):
            self.got.append(text)
    from server.sessions import Client
    session.attach(Client(Phone()))
    asyncio.run(manager.delete(chat["id"]))
    session._persist()                                   # a run that was just ending
    assert chats.list_chats() == [] and manager.get(chat["id"]) is None
    assert '"chat_deleted"' in Phone.got[-1]


def test_a_sleeping_phone_does_not_hold_up_the_others(manager, monkeypatch):
    import asyncio
    import time

    from server import sessions
    monkeypatch.setattr(sessions, "SEND_TIMEOUT", 0.05)
    got, closed = [], []

    class Awake:
        async def send_text(self, text):
            got.append(text)

    class Asleep:
        async def send_text(self, text):
            await asyncio.sleep(60)

        async def close(self):
            closed.append(1)

    async def scenario():
        session = manager.open("")
        for ws in (Asleep(), Awake()):
            session.attach(sessions.Client(ws))
        began = time.monotonic()
        for i in range(20):
            await session.broadcast(type="text", delta=str(i))
        await asyncio.sleep(0)
        return time.monotonic() - began, len(session.subscribers)
    took, left = asyncio.run(scenario())
    assert len(got) == 20 and closed and left == 1 and took < 1


def test_an_unused_chat_leaves_nothing_behind(manager):
    session = manager.open("")
    manager.reap(session)
    assert chats.list_chats() == []


def test_old_chats_go_but_pinned_ones_stay(tmp_chats, monkeypatch):
    monkeypatch.setattr(chats, "MAX_CHATS", 3)
    first = _chat("Keep me", "a")
    chats.set_pinned(first["id"], True)
    for i in range(5):
        _chat(f"c{i}", "x")
    titles = [r["title"] for r in chats.list_chats()]
    assert titles[0] == "Keep me" and len(titles) == 3


def test_the_list_notices_changes_on_disk(tmp_chats):
    chat = _chat("One", "a")
    assert chats.list_chats()[0]["title"] == "One"
    chats.rename(chat["id"], "Another name")
    assert chats.list_chats()[0]["title"] == "Another name"
