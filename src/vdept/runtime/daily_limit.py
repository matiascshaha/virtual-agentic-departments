"""What the department may spend in a day (R62).

Everything that runs counts, except for the reviewer (R40), which has no limit for the day. But only work that VD started by itself waits once the limit is reached: a manager does not take
its next message, and a worker puts its next task on hold. What the person asks for goes on, and so does work they wrote to today.
"""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from ..backends.base import Backend
from ..channels.terminal import HELLO
from ..department.config import Project
from ..messages.naming import Names
from ..records.base import PERSON, Message, Records
from .sending import send_task, tell_person_once
from .shared import Runtime


async def over_limit(project: Project, records: Records) -> bool:
    limit = project.daily_limit
    return limit is not None and await records.spent_today(limit.time_zone) >= limit.usd


async def is_held(rt: Runtime, request_id: str) -> bool:
    """Asked before each piece of work, so what today cost is kept for some seconds."""
    limit = rt.project.daily_limit
    if limit is None:
        return False
    if time.monotonic() - rt.spent_at >= rt.renew_every:
        rt.spent, rt.spent_at = await rt.records.spent_today(limit.time_zone), time.monotonic()
    return rt.spent >= limit.usd and await rt.records.may_wait(request_id, limit.time_zone)


async def send_held(project: Project, backend: Backend, names: Names) -> None:
    """Send the tasks on hold whose request may go on."""
    is_over = await over_limit(project, backend.records)
    for task, claimed in await backend.records.due_tasks(project.daily_limit.time_zone if is_over else None):
        await send_task(backend, names, task)
        await backend.records.task_resent(task.id, claimed)


async def tell_limit_reached(project: Project, backend: Backend, names: Names) -> None:
    """Once a day, where the person hears about the newest work that waits."""
    if not await over_limit(project, backend.records):
        return
    limit, records = project.daily_limit, backend.records
    notice_id = f"msg-limit-{datetime.now(ZoneInfo(limit.time_zone)):%Y-%m-%d}"
    if await records.get_message(notice_id):
        return
    for request in (await records.overview()).requests:
        if request.id.startswith(HELLO):
            continue  # its first message is a greeting, not this
        if request.by_itself and request.status not in ("done", "stopped") and await records.conversation(request.id):
            text = (
                f"Today's limit is reached: ${await records.spent_today(limit.time_zone):.2f} of ${limit.usd:.2f}. Work that VD started "
                f"by itself goes on after midnight ({limit.time_zone}). What you ask for goes on, and so does this work if you write here."
            )
            manager = await records.first_manager(request.id)
            return await tell_person_once(backend, names, Message(request.id, manager.id, PERSON, text, id=notice_id))
