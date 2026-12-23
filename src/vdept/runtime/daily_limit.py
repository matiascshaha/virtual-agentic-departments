"""What the department may spend in a day (R62).

Everything that runs counts, but only work that VD started by itself waits once the limit is reached: a manager does not take
its next message, and a worker puts its next task on hold. What the person asks for goes on, and so does work they wrote to today.
"""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from ..records.base import PERSON, Message
from .shared import Runtime


async def over_limit(rt: Runtime) -> bool:
    """Whether today's limit is reached. Asked before each piece of work, so the answer is kept for some seconds."""
    if rt.project.daily_limit is None:
        return False
    if time.monotonic() - rt.spent_at >= rt.renew_every:
        rt.spent = await rt.records.spent_today(rt.project.daily_limit.time_zone)
        rt.spent_at = time.monotonic()
    return rt.spent >= rt.project.daily_limit.usd


async def is_held(rt: Runtime, request_id: str) -> bool:
    return await over_limit(rt) and await rt.records.may_wait(request_id, rt.project.daily_limit.time_zone)


async def send_held(rt: Runtime) -> None:
    """Send the tasks on hold whose request may go on."""
    for task, claimed in await rt.records.due_tasks(rt.project.daily_limit.time_zone if await over_limit(rt) else None):
        await rt.send_task(task)
        await rt.records.task_resent(task.id, claimed)


async def tell_limit_reached(rt: Runtime) -> None:
    """Once a day, where the person hears about the newest work that waits."""
    if not await over_limit(rt):
        return
    limit = rt.project.daily_limit
    notice_id = f"msg-limit-{datetime.now(ZoneInfo(limit.time_zone)):%Y-%m-%d}"
    if await rt.records.get_message(notice_id):
        return
    for request in (await rt.records.overview()).requests:
        if request.by_itself and request.status != "done" and await rt.records.conversation(request.id):
            text = (
                f"Today's limit is reached: ${rt.spent:.2f} of ${limit.usd:.2f}. Work that VD started by itself goes on after midnight "
                f"({limit.time_zone}). What you ask for goes on, and so does this work if you write here."
            )
            manager = await rt.records.first_manager(request.id)
            return await rt.tell_person_once(Message(request.id, manager.id, PERSON, text, id=notice_id))
