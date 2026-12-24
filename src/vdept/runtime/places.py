"""How many agents work at once (R64): each needs a place, and ``limits.max_agents`` says how many there are."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from ..backends.base import Delivery
from ..records.base import Lock, LockLost
from .heartbeat import heartbeat
from .shared import Runtime


@contextlib.asynccontextmanager
async def place_for_turn(rt: Runtime, lock: Lock, delivery: Delivery) -> AsyncIterator[None]:
    """Wait for a place, and have it for one turn of a manager."""
    async with heartbeat(rt, delivery, None):
        while True:
            if await rt.records.take_place(lock, rt.registry.limits.max_agents):
                break
            await asyncio.sleep(rt.place_every)
    try:
        yield
    finally:
        with contextlib.suppress(LockLost):
            await rt.records.set_place(lock, None)


@contextlib.asynccontextmanager
async def place_free_while_waiting(rt: Runtime, lock: Lock) -> AsyncIterator[None]:
    """A worker that waits for an answer lets another agent work, but keeps its files. It goes on at once when the answer is there,
    even when that makes one too many: its run is already going, and its time is running."""
    await rt.records.set_place(lock, "waiting")
    try:
        yield
    finally:
        await rt.records.set_place(lock, "task")
