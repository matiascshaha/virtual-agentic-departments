from __future__ import annotations

import asyncio
import contextlib

from ..backends.base import Delivery
from .shared import Runtime, log


@contextlib.asynccontextmanager
async def heartbeat(rt: Runtime, delivery: Delivery | None, lease_key: str | None, owner: str = ""):
    """Keep the message from being redelivered and the lease from expiring while working."""
    lost = asyncio.Event()

    async def beat() -> None:
        while True:
            await asyncio.sleep(rt.renew_every)
            if delivery is not None:
                with contextlib.suppress(Exception):
                    await delivery.in_progress()
            try:
                if lease_key is not None and not await rt.backend.leases.renew(lease_key, owner or rt.copy_id):
                    log.warning("lost lease %s", lease_key)
                    lost.set()
            except Exception as e:
                log.warning("could not renew lease %s; trying again: %s", lease_key, e)

    task = asyncio.create_task(beat())
    try:
        yield lost
    finally:
        task.cancel()
        await asyncio.wait({task})  # unlike suppressing CancelledError, this lets a stop of the caller through
