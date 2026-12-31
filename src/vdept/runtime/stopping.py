"""A person can stop a request (R68).

The records say that it is stopped. The machines at work on it look every few seconds, and cut off what they are doing. A worker's
work so far is pushed and its task has ended. A manager keeps its scope, and goes on with what the person writes next.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import datetime

from ..records.base import Agent, Message, Stop, Task, note_id
from .shared import Runtime, Turn, log


class Stopped(Exception):
    """A person stopped the request while an agent worked on it."""


@contextlib.asynccontextmanager
async def until_stopped(rt: Runtime, request_id: str, before: Stop) -> AsyncIterator[None]:
    """Cut the work off with Stopped once the request is stopped, also when it goes on again already. ``before`` is how it stood
    before the work began."""
    work = asyncio.timeout(None)

    async def watch() -> None:
        while True:
            await asyncio.sleep(rt.stop_every)
            try:
                if (await rt.records.stopped(request_id)).count != before.count:
                    work.reschedule(0)  # a time in the past: now
                    return
            except Exception as e:
                log.warning("could not see whether %s is stopped; trying again: %s", request_id, e)

    try:
        async with work:
            watching = asyncio.create_task(watch())
            try:
                yield
            finally:
                watching.cancel()
    except TimeoutError:
        if work.expired():
            raise Stopped from None
        raise


async def end_run(turn: Turn) -> None:
    """Note how the runs ended that were cut off, if any were going."""
    for run in turn.runs:
        await turn.rt.end_run(run, "stopped", None, lock=turn.lock)


async def words(rt: Runtime, me: Agent, task: Task, message: Message | None, sent_at: str) -> str:
    """What a manager has to know about a stop, before the message it is about to read. Mail from before the stop can still be on its
    way, and must not make it carry on with what the person stopped."""
    resumed_by = (await rt.records.stopped(me.request_id)).resumed_by
    resumed = resumed_by and await rt.records.get_message(resumed_by)
    is_that = bool(resumed and message and message.id in (resumed.id, note_id(resumed.id)))
    if not resumed or (message and not is_that and message.created_at > resumed.created_at):
        return ""
    if is_that:
        return (
            "The person had stopped all work on this request. Every run was cut off, yours too, and what was built so far is on the "
            "branches. Now they wrote the message below, and work goes on. Do what it asks. Start again only what it needs, and give a "
            "worker that was cut off its piece again with its agent id. A manager below you waits until you write to it. If you cannot tell whether they want the rest, ask.\n\n"
            f"The work this is about:\n\n{task.instructions}\n\n"
        )
    if not message and datetime.fromisoformat(sent_at) > resumed.created_at:
        return ""
    return (
        "The message below is from before the person stopped all work on this request. Since then they wrote:\n\n"
        f"{resumed.text}\n\nThat counts more than your plan. Do not carry on with what they stopped unless they ask for it.\n\n"
    )
