"""Work that goes on after the request that asked for it has been answered.

asyncio only keeps a weak reference to a task: one that nobody holds can be
collected halfway through, and an exception in it is never seen. `spawn` holds
the task until it is finished and logs what went wrong."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Coroutine

log = logging.getLogger("pocketadm")
_running: set[asyncio.Task] = set()


def _finished(task: asyncio.Task) -> None:
    _running.discard(task)
    if not task.cancelled() and task.exception():
        log.error("background task %s failed", task.get_name(), exc_info=task.exception())


def spawn(work: Coroutine, name: str = "") -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(work, name=name or getattr(work, "__qualname__", None))
    _running.add(task)
    task.add_done_callback(_finished)
    return task


def every(seconds: float, work: Callable[[], object | Awaitable], name: str,
          first: float = 60) -> asyncio.Task:
    """Repeat `work` (a plain function runs in a thread); one failure does not
    end the series."""
    async def loop() -> None:
        await asyncio.sleep(first)
        while True:
            try:
                if asyncio.iscoroutinefunction(work):
                    await work()
                else:
                    await asyncio.to_thread(work)
            except Exception:  # noqa: BLE001 — logged, the next round tries again
                log.exception("%s failed", name)
            await asyncio.sleep(seconds)
    return spawn(loop(), name)
