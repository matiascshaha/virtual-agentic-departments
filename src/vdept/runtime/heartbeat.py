from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from ..backends.base import Delivery
from ..records.base import Lock, LockLost
from .shared import Runtime, log


@contextlib.asynccontextmanager
async def heartbeat(rt: Runtime, delivery: Delivery | None, renew: Callable[[], Awaitable[bool]] | None):
    """Keep the message from being redelivered and the lock from running out while working."""
    lost = asyncio.Event()

    async def beat() -> None:
        while True:
            await asyncio.sleep(rt.renew_every)
            if delivery is not None:
                with contextlib.suppress(Exception):
                    await delivery.in_progress()
            try:
                if renew is not None and not lost.is_set() and not await renew():
                    log.warning("%s: lost a lock; another copy has taken over", rt.copy_id)
                    lost.set()
            except Exception as e:
                log.warning("could not renew a lock; trying again: %s", e)

    task = asyncio.create_task(beat())
    try:
        yield lost
    finally:
        task.cancel()
        await asyncio.wait({task})  # unlike suppressing CancelledError, this lets a stop of the caller through


@contextlib.asynccontextmanager
async def while_locked(rt: Runtime, lock: Lock, delivery: Delivery | None = None):
    """Renew an agent's lock while working. Once another copy has it, stop the work right there with LockLost."""
    work = asyncio.timeout(None)

    async def stop_when(lost: asyncio.Event) -> None:
        await lost.wait()
        work.reschedule(0)  # a time in the past: now

    try:
        async with heartbeat(rt, delivery, lambda: rt.records.renew(lock)) as lost, work:
            watch = asyncio.create_task(stop_when(lost))
            try:
                yield
            finally:
                watch.cancel()
    except TimeoutError:
        if work.expired():
            raise LockLost(lock) from None
        raise
