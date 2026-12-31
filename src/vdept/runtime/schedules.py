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
        is_over = last is None or await backend.records.request_status(last) == "done" or (await backend.records.stopped(last)).is_stopped
        if not is_over:
            log.info("%s does not start: %s is still open", schedule.name, last)
            continue
        await send_request(backend, names, schedule.target, schedule.request, "schedule", schedule.conversation, request_id, by_itself=True)
        started.append(request_id)
    return started
