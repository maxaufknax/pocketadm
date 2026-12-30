"""Persistent, server-side terminal sessions (tmux-style).

The old model tied one PTY to one WebSocket: closing the app killed the shell.
Here the PTY lives in a server-side session object instead — websockets only
*attach* to it. That means:

  - locking the phone / switching devices does NOT kill what's running
    (Claude Code, a compile, a migration keep going in the background),
  - the same session can be watched live from several devices at once
    (like the Vibe chats), and
  - re-attaching replays the recent scrollback so you see where things stand.

Sessions hold a bounded ring buffer of raw terminal output (~256 KB). Replaying
it into a fresh xterm reproduces the screen well enough in practice — the same
trade ttyd/tmux attach make. Sessions do not survive a PocketADM restart
(the processes are its children); that limitation is by design and documented
in the UI.
"""
import asyncio
import codecs
import os
import pty
import secrets
import signal
import struct
import time

import fcntl
import termios

from fastapi import WebSocket

from . import tasks, terminal

BUFFER_CAP = 256 * 1024          # scrollback bytes kept per session
MAX_LIVE = 12                    # refuse to spawn more concurrent shells
BACKLOG_CAP = 1024 * 1024        # unsent output per device before it starts over
INPUT_CAP = 8 * 1024 * 1024      # unread input per session
SEND_TIMEOUT = 30                # a device that takes nothing for this long is gone
DEAD_LINGER = 30 * 60            # ended sessions stay listed this long (s)


class Viewer:
    """One attached device. Output waits here while its connection is slow, goes
    out in order and in as few frames as possible — a flood of small sends used
    to pile up without limit behind a phone that had gone to sleep."""

    def __init__(self, session: "TermSession", ws: WebSocket):
        self.session, self.ws = session, ws
        self._waiting: list[str] = []
        self._size = 0
        self._wake = asyncio.Event()
        self._closing = False
        self.closes = False

    def push(self, text: str) -> None:
        self._waiting.append(text)
        self._size += len(text)
        if self._size > BACKLOG_CAP:
            # too far behind to catch up line by line: start over from the
            # scrollback, which holds the end of what was missed
            self._waiting = ["\x1bc", self.session.scrollback()]
            self._size = sum(map(len, self._waiting))
        self._wake.set()

    def finish(self) -> None:
        self._closing = True
        self._wake.set()

    async def pump(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            text, self._waiting, self._size = "".join(self._waiting), [], 0
            if text:
                await asyncio.wait_for(self.ws.send_text(text), SEND_TIMEOUT)
            if self._closing and not self._waiting:
                return


class TermSession:
    def __init__(self, context: str, title: str):
        self.id = secrets.token_hex(4)
        self.context = context
        self.title = title or context
        self.created = time.time()
        self.last_active = self.created
        self.ended_at: float | None = None
        self.alive = False
        self.pid = -1
        self.fd = -1
        self.cols = 80
        self.rows = 24
        self.buffer = bytearray()
        self.viewers: set[Viewer] = set()
        # a read can end in the middle of a character ("ü" is two bytes)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._input = bytearray()

    # ---------------------------------------------------------- lifecycle

    def spawn(self) -> None:
        cmd = terminal.build_command(self.context)   # raises ValueError on bad ctx
        pid, fd = pty.fork()
        if pid == 0:  # child
            env = dict(os.environ, TERM="xterm-256color", LANG="C.UTF-8")
            if self.context == "local":
                env = terminal._local_env(env)
            try:
                os.execvpe(cmd[0], cmd, env)
            except FileNotFoundError:
                os.write(2, f"{cmd[0]}: not found\n".encode())
            os._exit(1)
        self.pid, self.fd = pid, fd
        self.alive = True
        os.set_blocking(fd, False)
        asyncio.get_running_loop().add_reader(fd, self._on_readable)

    def _on_readable(self) -> None:
        try:
            data = os.read(self.fd, 65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if data:
            self.last_active = time.time()
            self.buffer.extend(data)
            if len(self.buffer) > BUFFER_CAP:
                # trim from the front, preferably to a line break so the
                # replayed scrollback doesn't start mid-escape-sequence
                excess = len(self.buffer) - BUFFER_CAP
                nl = self.buffer.find(b"\n", excess, excess + 4096)
                del self.buffer[: (nl + 1) if nl != -1 else excess]
            self._broadcast(self._decoder.decode(data))
        else:
            self._mark_ended()

    def scrollback(self) -> str:
        """What a device that attaches now sees first: everything that has been
        sent, but not the half of a character the others are still waiting for."""
        half = len(self._decoder.getstate()[0])
        raw = bytes(self.buffer[:len(self.buffer) - half])
        start = 0                       # trimmed inside a character: skip its rest
        while start < min(3, len(raw)) and raw[start] & 0xC0 == 0x80:
            start += 1
        return raw[start:].decode("utf-8", "replace")

    def _mark_ended(self) -> None:
        loop = asyncio.get_running_loop()
        for stop in (loop.remove_reader, loop.remove_writer):
            try:
                stop(self.fd)
            except Exception:
                pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.alive = False
        self.ended_at = time.time()
        self._broadcast("\r\n\x1b[90m[session ended]\x1b[0m\r\n")
        for viewer in self.viewers:
            if viewer.closes:
                viewer.finish()
        tasks.spawn(self._reap_child())

    async def _reap_child(self) -> None:
        """Collect the exit status so the child doesn't linger as a zombie."""
        for _ in range(20):
            try:
                pid, _status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                return
            if pid:
                return
            await asyncio.sleep(0.5)
        try:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except (ProcessLookupError, ChildProcessError, OSError):
            pass

    def _broadcast(self, text: str) -> None:
        if text:
            for viewer in self.viewers:
                viewer.push(text)

    # -------------------------------------------------------------- input

    def write(self, data: bytes) -> None:
        """Type into the terminal. It takes a few KB at a time; what does not fit
        waits — a long paste used to lose everything after the first part."""
        if not self.alive or len(self._input) + len(data) > INPUT_CAP:
            return
        self._input += data
        self._flush()

    def _flush(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self._input:
                del self._input[:os.write(self.fd, self._input[:4096])]
        except (BlockingIOError, InterruptedError):
            loop.add_writer(self.fd, self._flush)
            return
        except OSError:
            self._input.clear()
        loop.remove_writer(self.fd)

    def resize(self, cols: int, rows: int) -> None:
        if not self.alive:
            return
        self.cols, self.rows = (max(2, min(1000, n)) for n in (cols, rows))
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))
        except OSError:
            pass

    # ------------------------------------------------------------- client

    async def attach(self, ws: WebSocket, closes: bool = False) -> None:
        """Replay scrollback, then pump client frames until it disconnects.
        Detaching leaves the session (and whatever runs in it) untouched.
        `closes`: hang up when the shell ends."""
        viewer = Viewer(self, ws)
        viewer.closes = closes
        # nothing may happen between the replay and joining: output of that
        # moment would be missing
        if self.buffer:
            viewer.push(self.scrollback())
        if not self.alive:
            viewer.push("\r\n\x1b[90m[this session has ended — scrollback only]\x1b[0m\r\n")
        self.viewers.add(viewer)
        sending = asyncio.ensure_future(viewer.pump())
        reading = asyncio.ensure_future(self._read_client(ws))
        try:
            await asyncio.wait({sending, reading}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.viewers.discard(viewer)
            for job in (sending, reading):
                job.cancel()
            await asyncio.gather(sending, reading, return_exceptions=True)
        try:
            await ws.close()
        except Exception:
            pass                    # the client hung up first

    async def _read_client(self, ws: WebSocket) -> None:
        while True:
            msg = await ws.receive_json()
            if msg.get("type") == "input" and self.alive:
                self.last_active = time.time()
                self.write(str(msg.get("data", "")).encode("utf-8", "surrogatepass"))
            elif msg.get("type") == "resize":
                try:
                    self.resize(int(msg.get("cols", 80)), int(msg.get("rows", 24)))
                except (TypeError, ValueError):
                    pass

    def kill(self) -> None:
        """End the session for real: polite EOF first (lets `su -`/exec'd
        shells exit cleanly so their --rm helper containers get removed),
        then signals."""
        if self.alive:
            self._input.clear()
            self.write(b"\x03\x04")      # ^C anything in the foreground, ^D the shell

            async def _finish(pid: int) -> None:
                await asyncio.sleep(1.5)
                for sig in (signal.SIGHUP, signal.SIGTERM):
                    try:
                        os.killpg(pid, sig)      # the shell leads its own group
                    except (ProcessLookupError, PermissionError):
                        return
            tasks.spawn(_finish(self.pid))

    def meta(self) -> dict:
        return {
            "id": self.id, "title": self.title, "context": self.context,
            "created": self.created, "last_active": self.last_active,
            "alive": self.alive, "clients": len(self.viewers),
        }


_sessions: dict[str, TermSession] = {}


def _reap() -> None:
    now = time.time()
    for sid, s in list(_sessions.items()):
        if not s.alive and not s.viewers and now - (s.ended_at or 0) > DEAD_LINGER:
            del _sessions[sid]


def create(context: str, title: str = "") -> TermSession:
    _reap()
    if sum(1 for s in _sessions.values() if s.alive) >= MAX_LIVE:
        raise ValueError(f"too many open sessions (max {MAX_LIVE}) — close one first")
    s = TermSession(context, title)
    s.spawn()
    _sessions[s.id] = s
    return s


def get(sid: str) -> TermSession | None:
    return _sessions.get(sid)


def list_meta() -> list[dict]:
    _reap()
    return sorted((s.meta() for s in _sessions.values()),
                  key=lambda m: m["last_active"], reverse=True)


def close(sid: str) -> bool:
    s = _sessions.pop(sid, None)
    if not s:
        return False
    s.kill()
    return True
