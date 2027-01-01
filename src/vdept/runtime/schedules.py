"""Requests that start every day, such as the nightly cleanup (R39).

Nothing in the department watches the clock. The scheduler of the place it runs in does, a Kubernetes CronJob or the
computer's own, and runs `vd start-due`.
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from ..backends.base import Backend
from ..channels.terminal import send_request
from ..department.config import Project
from ..messages.naming import Names
from ..records.base import Records

log = logging.getLogger("vdept")


async def start_due(project: Project, backend: Backend, names: Names) -> list[str]:
    """Start the schedules whose time has passed today, unless the last request of one is still open (one that a person stopped is not). Returns the new requests.

    The id holds the date, so however often this runs, a schedule has one request a day. At the daily limit it starts too, and
    waits like other work (R62): tomorrow, today's would be forgotten.
    """
    started = []
    for schedule in project.schedules:
        now = datetime.now(ZoneInfo(schedule.time_zone))
        prefix = f"req-{schedule.name}"
        request_id = f"{prefix}-{now:%Y-%m-%d}"
        last = await backend.records.latest_dated(prefix)
        if f"{now:%H:%M}" < schedule.at or (last and last >= request_id):
            continue
        if last and await _is_open(backend.records, last, schedule.conversation):
            log.info("%s does not start: %s is still open", schedule.name, last)
            continue
        await send_request(backend, names, schedule.target, schedule.request, "schedule", schedule.conversation, request_id, by_itself=True)
        started.append(request_id)
    return started


async def _is_open(records: Records, request_id: str, first_conversation: str | None) -> bool:
    """A stopped request is over, unless a person had another one start fresh in its thread (R76). A conversation that is still the one
    of the schedule has no thread yet, and can hold other schedules."""
    conversation = await records.conversation(request_id)
    if conversation and conversation != first_conversation:
        request_id = await records.latest_request(conversation)
    return await records.request_status(request_id) != "done" and not (await records.stopped(request_id)).is_stopped
