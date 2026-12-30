"""The terminal: every character arrives whole, long pastes arrive complete, and a
slow phone neither loses the picture nor costs the server its memory."""
import asyncio
import json
import os

import pytest

from server import hostrun, terminal, termsessions
from server.termsessions import TermSession, Viewer


class Phone:
    """A connected client: what it types, what it was shown."""
    def __init__(self, *typed):
        self.typed = [json.dumps(t) for t in typed]
        self.shown, self.closed, self.gate = [], False, asyncio.Event()

    @property
    def screen(self):
        return "".join(self.shown)

    async def send_text(self, text):
        self.shown.append(text)

    async def receive_json(self):
        if self.typed:
            return json.loads(self.typed.pop(0))
        await self.gate.wait()
        raise RuntimeError("gone")

    async def close(self, code=1000):
        self.closed = True


@pytest.fixture
def shell(monkeypatch):
    def use(*command):
        monkeypatch.setattr(terminal, "build_command", lambda context: list(command))
        s = TermSession("test", "")
        s.spawn()
        return s
    return use


async def until(done, seconds=8):
    for _ in range(int(seconds * 100)):
        if done():
            return True
        await asyncio.sleep(0.01)
    return False


def test_characters_split_between_reads_arrive_whole():
    async def scenario():
        s, phone = TermSession("test", ""), Phone()
        viewer = Viewer(s, phone)
        s.viewers.add(viewer)
        pump = asyncio.ensure_future(viewer.pump())
        read, write = os.pipe()
        os.set_blocking(read, False)
        s.fd = read
        raw = "Grüße → 🎉".encode()
        for i in range(len(raw)):
            os.write(write, raw[i:i + 1])
            s._on_readable()
            if i == 3:                          # someone joins in the middle of the "ü"
                assert "\ufffd" not in s.scrollback()
        await asyncio.sleep(0.01)
        pump.cancel()
        os.close(read), os.close(write)
        return phone.screen, s.scrollback()
    assert asyncio.run(scenario()) == ("Grüße → 🎉", "Grüße → 🎉")


def test_scrollback_cut_inside_a_character():
    s = TermSession("test", "")
    s.buffer = bytearray("üa".encode()[1:])
    assert s.scrollback() == "a"


def test_a_long_paste_arrives_complete(shell):
    text = "".join(f"line {i:06d} äöü\n" for i in range(20_000))      # ~400 KB

    async def scenario():
        s = shell("sh", "-c", f"stty raw -echo; echo ready; head -c {len(text.encode())} | cksum; sleep 5")
        phone = Phone()
        task = asyncio.ensure_future(s.attach(phone))
        assert await until(lambda: "ready" in phone.screen)
        s.write(text.encode())
        assert await until(lambda: str(len(text.encode())) in phone.screen)
        s.kill()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return phone.screen
    import subprocess
    want = subprocess.run(["cksum"], input=text.encode(), capture_output=True).stdout.decode().split()[0]
    assert want in asyncio.run(scenario())


def test_a_device_that_falls_behind_starts_over_from_the_scrollback(monkeypatch):
    monkeypatch.setattr(termsessions, "BACKLOG_CAP", 1000)

    async def scenario():
        s = TermSession("test", "")
        viewer = Viewer(s, Phone())
        s.buffer = bytearray(b"the end of it")
        for _ in range(50):
            viewer.push("x" * 100)
        return viewer
    viewer = asyncio.run(scenario())
    assert viewer._size <= 1000 and "the end of it" in "".join(viewer._waiting)


def test_joining_shows_what_happened_and_what_comes(shell):
    async def scenario():
        s = shell("sh", "-c", "echo before; read x; echo got:$x; sleep 5")
        assert await until(lambda: b"before" in s.buffer)
        phone = Phone({"type": "resize", "cols": 99999, "rows": -3}, {"type": "resize", "cols": "x"},
                      {"type": "input", "data": "hey\r"})
        task = asyncio.ensure_future(s.attach(phone))
        assert await until(lambda: "got:hey" in phone.screen)
        size = (s.cols, s.rows)
        s.kill()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return phone.screen, size
    screen, size = asyncio.run(scenario())
    assert screen.index("before") < screen.index("got:hey") and size == (1000, 2)


def test_a_one_connection_shell_ends_with_it(shell):
    async def scenario():
        shell("true")
        phone = Phone()
        await asyncio.wait_for(terminal.handle_terminal(phone, "local"), 8)
        return phone
    phone = asyncio.run(scenario())
    assert phone.closed and "[session ended]" in phone.screen


# ------------------------------------------------------------- commands

def run(command, timeout=10, cap=20_000):
    async def scenario():
        proc = await asyncio.create_subprocess_shell(command, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.STDOUT,
                                                     start_new_session=True)
        return await hostrun.collect(proc, timeout, cap)
    return asyncio.run(scenario())


def test_endless_output_keeps_its_beginning_and_end():
    out, finished = run("echo first; head -c 3000000 /dev/zero | tr '\\0' x; echo; echo last")
    assert finished and out.startswith("first\n") and out.endswith("last\n")
    assert len(out) < 45_000 and "MB left out" in out


def test_short_output_is_untouched():
    assert run("printf 'a\\nb\\n'") == ("a\nb\n", True)


def test_a_command_that_hangs_shows_what_it_said_so_far():
    import time
    began = time.monotonic()
    out, finished = run("echo working; sleep 30; echo done", timeout=0.5)
    assert out == "working\n" and not finished
    assert time.monotonic() - began < 5             # nor does it wait for what it started


def test_a_missing_folder_stops_the_whole_command(monkeypatch):
    seen = []

    async def fake(*argv, **kw):
        seen.append(argv[-1])
        return await real("true", stdout=asyncio.subprocess.PIPE)
    real = asyncio.create_subprocess_exec
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    asyncio.run(hostrun.run("ls; pwd", cwd="/srv/it's here"))
    assert seen[0] == "cd '/srv/it'\\''s here' || exit 1\nls; pwd"
