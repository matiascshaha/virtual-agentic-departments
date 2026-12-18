from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from ..backends.base import Delivery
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
