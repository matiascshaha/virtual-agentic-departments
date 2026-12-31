"""The answers to "status", "routines" and "notes" in Slack (R74): from the records, at once, and without a model."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from ..backends.base import Backend
from ..department.config import Project
from ..records.base import Member, Request
from ..records.describe import cost, duration, first_line, open_questions
from ..runtime.backlog import waits_for
from ..runtime.routines import in_words, when
from . import slack_checklist

STATUS = r"[!/]?status|what(?:['’]?s|\s+is)\s+(?:going\s+on|happening|the\s+status)(?:\s+(?:here|now|right\s+now))?|what\s+are\s+you\s+(?:working\s+on|doing)(?:\s+(?:now|right\s+now))?"
ROUTINES = r"[!/]?routines"
NOTES = r"[!/]?notes|what\s+do\s+you\s+remember"
MOST_SHOWN = 10  # requests under one heading

Link = Callable[[str], Awaitable[str]]  # a request id to the address of its thread, or nothing


def is_status(text: str) -> bool:
    return _is(STATUS, text)


def is_routines(text: str) -> bool:
    return _is(ROUTINES, text)


def is_notes(text: str) -> bool:
    return _is(NOTES, text)


def _is(words: str, text: str) -> bool:
    return bool(re.fullmatch(rf"(?:{words})[\s?.!]*", text.strip(), re.IGNORECASE))


async def department(backend: Backend, project: Project, link: Link) -> str:
    """Everything that is going on."""
    records = backend.records
    requests = [request for request in (await records.overview()).requests if request.status != "done"]
    parts: dict[str, list[str]] = {"working": [], "blocked": [], "stopped": []}
    for request in reversed(requests):  # oldest first
        state, line = await _line(backend, project, request)
        address = await link(request.id)
        name = first_line(request.text, 80).replace("[", "(").replace("]", ")")
        parts[state].append(f"- {f'[{name}]({address})' if address else name}: {line}")
    titles = {"working": "Working on", "blocked": "Waiting for you", "stopped": "Stopped"}
    lines = []
    for state, title in titles.items():
        found = parts[state]
        if found:
            more = [f"- and {len(found) - MOST_SHOWN} more"] if len(found) > MOST_SHOWN else []
            lines += [f"**{title}**", *found[-MOST_SHOWN:], *more, ""]
    if not lines:
        lines = ["Nothing is going on right now.", ""]
    if waiting := [goal for goal in await records.goals() if goal.request_id is None]:
        lines.append(f"In the backlog: {len(waiting)}, next is “{first_line(waiting[0].text, 80)}”.")
    if found := await records.routines():
        lines.append(f"Routines: {len(found)}, next is `{found[0].name}` {_moment(found[0].next_at, found[0].time_zone)}.")
    if limit := project.daily_limit:
        lines.append(f"Spent today: ${await records.spent_today(limit.time_zone):.2f} of ${limit.usd:.2f} (estimates at API prices).")
    if paused := await records.pause_ends_in():
        lines += [f"Paused: the usage limit of the Claude plan is reached. It tries again in {duration(paused)}."] if paused > 0 else []
    return "\n".join(lines).strip()


async def one_request(backend: Backend, project: Project, request_id: str) -> str:
    """The request of one thread, and who is at it."""
    overview = await backend.records.overview(request_id)
    [request] = overview.requests
    spent = f"Spent on it: {cost(run for member in overview.members for run in member.runs)} (an estimate at API prices)."
    if request.status == "done":
        return f"This is done. {spent}"
    _, line = await _line(backend, project, request)
    at_work = [f"- {_who(member)}, for {duration(member.runs[-1].seconds or 0)}" for member in overview.members if _is_running(member)]
    return "\n".join([line[0].upper() + line[1:] + ".", *at_work, spent])


async def routines(backend: Backend) -> str:
    lines = [
        f"- `{routine.name}`: {when(routine)}. Next {_moment(routine.next_at, routine.time_zone)}. {first_line(routine.request, 150)}"
        for routine in await backend.records.routines()
    ]
    if not lines:
        return "There are no routines. To set one up, write for example: every weekday at 9, check the failing tests and tell me."
    return "\n".join(["**Routines**", *lines, "", "To change or stop one, just say so."])


async def notes(backend: Backend) -> str:
    lines = [f"- {note.text}" for note in await backend.records.notes()]
    if not lines:
        return "Nothing yet. Write for example: remember that I want reports as tables."
    return "\n".join(["**What you asked me to remember**", *lines, "", "To change or drop one, just say so."])


async def _line(backend: Backend, project: Project, request: Request) -> tuple[str, str]:
    """The state of a request, and that state in a few words."""
    overview, messages = await backend.records.overview(request.id), await backend.records.messages([request.id])
    now = slack_checklist.of(overview, project.project, [], bool(open_questions(messages)))
    done = f"{sum(step.status == 'done' for step in now.steps)} of {len(now.steps)} steps done" if now.steps else ""
    if now.state == "blocked":
        return "blocked", waits_for(request.id, overview, messages)
    if now.state == "stopped":
        return "stopped", done or "write in its thread to go on"
    running = [member for member in overview.members if _is_running(member)]
    merges = [pull.url for pull in overview.open_pulls if pull.is_for_person and not pull.is_held and not pull.is_gone]
    if not running and merges:
        return "blocked", f"merge {', '.join(merges)}"
    return "working", done or ("reading it" if running else "waiting for its turn")


def _is_running(member: Member) -> bool:
    return bool(member.agent.machine and member.runs and member.runs[-1].result is None)


def _who(member: Member) -> str:
    return member.agent.name or ("The manager" if member.agent.manager_id is None else f"A {member.agent.role}")


def _moment(at: datetime, zone: str) -> str:
    there = at.astimezone(ZoneInfo(zone))
    today = datetime.now(UTC).astimezone(ZoneInfo(zone)).date()
    days = (there.date() - today).days
    return f"{'today' if days == 0 else 'tomorrow' if days == 1 else f'on {in_words(there)}'} at {there:%H:%M}"
