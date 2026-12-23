"""Requests that start by themselves every day, such as the nightly cleanup (R39)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from ..channels.terminal import send_request
from .daily_limit import over_limit
from .shared import Runtime, log


async def start_due(rt: Runtime, role: str) -> None:
    """Start the role's schedules whose time has passed today, unless the last request of one is still open
    or the daily limit is reached (R62).

    The id holds the date, so however many copies look, a day has one request.
    """
    if not rt.project.schedules or await over_limit(rt):
        return
    for schedule in rt.project.schedules:
        now = datetime.now(ZoneInfo(schedule.time_zone))
        if schedule.target != role or f"{now:%H:%M}" < schedule.at:
            continue
        prefix = f"req-{schedule.name}"
        request_id = f"{prefix}-{now:%Y-%m-%d}"
        last = await rt.records.latest_dated(prefix)
        if last and (last >= request_id or await rt.records.request_status(last) != "done"):
            continue
        conversation = f"slack-channel:{schedule.slack_channel}" if schedule.slack_channel else None
        await send_request(rt.backend, rt.names, role, schedule.request, "schedule", conversation, request_id, by_itself=True)
        log.info("%s: started %s on schedule", role, request_id)
