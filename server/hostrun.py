"""Run agent commands and file writes directly on the HOST.

The app container mounts the host filesystem read-only at /host, so the agent
could inspect the server but not act on it like an admin would: host paths
needed the /host prefix, edits failed on the ro mount, and compose builds from
/host resolved relative bind mounts wrongly. This module gives the agent a real
host execution context using the same throwaway chroot-into-/host helper that
hostuser.py and terminal.py already use (no new trust boundary — the app holds
the Docker socket and is root-on-host either way):

    docker run --rm -i --network host -v /:/host <image> chroot /host bash -c …

Inside the chroot, paths are the host's real paths, the filesystem is
writable, and /var/run/docker.sock is the host's own socket, so docker compose
run from a project's working dir behaves exactly as if typed on the host.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import uuid

from . import tasks

HELPER_IMAGE = os.environ.get("HELMSMAN_IMAGE", "helmsman:latest")
HOST = "/host"
_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def available() -> bool:
    return (os.path.isdir(HOST)
            and os.path.exists("/var/run/docker.sock")
            and shutil.which("docker") is not None)


def to_host_path(path: str) -> str:
    """Translate an in-container view of a host path to the real host path."""
    if path == HOST:
        return "/"
    if path.startswith(HOST + "/"):
        return path[len(HOST):]
    return path


def host_cwd_for(workdir: str) -> str | None:
    """The host-side working directory for a session workdir, or None if the
    workdir only exists inside the app container (e.g. /data)."""
    cand = to_host_path(workdir or "/")
    return cand if os.path.isdir(HOST + cand) else None


async def run(command: str, timeout: int = 60, cwd: str | None = None) -> tuple[int, str]:
    """Execute a shell command on the host as root. Returns (exit_code, output)."""
    name = f"pocketadm-exec-{uuid.uuid4().hex[:10]}"
    # not `cd … && command`: with "a; b" only a would depend on the folder, and
    # b would run wherever the shell happens to be
    script = command if not cwd else f"cd {_sq(cwd)} || exit 1\n{command}"
    # --pid host: systemctl, ps and kill act on the host's processes. Without
    # it systemd refuses the connection ("Failed to connect to bus") and the
    # assistant could not manage a single service.
    argv = ["docker", "run", "--rm", "-i", "--name", name, "--network", "host", "--pid", "host",
            "--label", "pocketadm.helper=exec",
            "-v", "/:/host", "-e", "LANG=C.UTF-8", "-e", f"PATH={_PATH}",
            HELPER_IMAGE, "chroot", HOST, "/bin/bash", "-c", script]
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, finished = await collect(proc, timeout)
    if not finished:
        # killing the docker CLI client does not stop the helper container
        tasks.spawn(_reap(name))
        return 124, (out + "\n" if out.strip() else "") + f"[timed out after {timeout}s]"
    return proc.returncode or 0, out


OUTPUT_CAP = 2 * 1024 * 1024


async def collect(proc: asyncio.subprocess.Process, timeout: float,
                  cap: int = OUTPUT_CAP) -> tuple[str, bool]:
    """A command's output and whether it finished in time (it is killed if not).
    Of an endless stream only the beginning and the end are kept: `cat` on a
    20 GB log must not take the server's memory with it."""
    head, tail, dropped = bytearray(), bytearray(), 0

    async def read() -> None:
        nonlocal dropped
        while chunk := await proc.stdout.read(65536):
            room = cap // 2 - len(head)
            if room > 0:
                head.extend(chunk[:room])
                chunk = chunk[room:]
            tail.extend(chunk)
            if len(tail) > cap:
                dropped += len(tail) - cap // 2
                del tail[:len(tail) - cap // 2]
        await proc.wait()

    finished = True
    try:
        await asyncio.wait_for(read(), timeout)
    except asyncio.TimeoutError:
        finished = False
        await end(proc)
    gap = f"\n… [{dropped / 1e6:.1f} MB left out] …\n" if dropped else ""
    return (head.decode("utf-8", "replace") + gap + tail.decode("utf-8", "replace"), finished)


async def end(proc: asyncio.subprocess.Process) -> None:
    """Kill a command together with everything it started. Its children hold on
    to its output, and waiting for that would wait for them to finish."""
    try:
        if os.getpgid(proc.pid) == proc.pid:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(proc.wait(), 2)
    except asyncio.TimeoutError:
        pass


async def write_file(path: str, content: str) -> None:
    """Write a file on the host. Overwrites keep the file's owner and mode;
    new files inherit the parent directory's owner instead of staying root's."""
    script = ('d="$(dirname "$1")"; mkdir -p "$d" || exit 1; '
              'if [ ! -e "$1" ]; then : > "$1" && '
              'chown --reference="$d" "$1" 2>/dev/null; fi; '
              'cat > "$1"')
    argv = ["docker", "run", "--rm", "-i", "--name", f"pocketadm-write-{uuid.uuid4().hex[:10]}",
            "--label", "pocketadm.helper=write", "-v", "/:/host",
            HELPER_IMAGE, "chroot", HOST, "/bin/sh", "-c", script, "sh", path]
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(content.encode()), 60)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("host write timed out")
    if proc.returncode != 0:
        raise RuntimeError(out.decode("utf-8", "replace").strip() or "host write failed")


async def _reap(name: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "docker", "rm", "-f", name,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await proc.wait()


def _sq(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"
