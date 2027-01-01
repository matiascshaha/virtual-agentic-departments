"""The backlog (R61): goals the person wrote down, which VD starts one after the other when it has room.

A goal becomes an ordinary request. No agent looks at the list: `vd start-due` does, which the scheduler of the place VD runs in
starts every few minutes. The records see to it that a goal starts once.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ..backends.base import Backend
from ..department.config import Backlog, Project
from ..messages.envelope import new_id
from ..messages.naming import Names, token
from ..records.base import PERSON, Agent, Goal, Member, Message, Overview, Pull, Task
from ..records.describe import first_line, open_questions
from .daily_limit import over_limit, send_held, tell_limit_reached
from .sending import send_saved, tell_person_once

MOST_WAITING = 5  # goals that wait for the person. It also stops a broken setup from failing the whole list, one by one
AT_REST = timedelta(minutes=5)
SETTLED = timedelta(minutes=2)  # a result that a crash kept from the manager has come back by then


@dataclass
class Standing:
    """How the list stands."""

    at_work: list[Goal]
    waiting_for_person: list[Goal]
    next: list[Goal]


async def standing(backend: Backend, names: Names, managers: Collection[str]) -> Standing:
    goals = await backend.records.goals()
    started = [goal for goal in goals if goal.request_id]
    busy = [goal for goal in started if await is_at_work(backend, names, managers, goal.request_id)]
    return Standing(busy, [goal for goal in started if goal not in busy], [goal for goal in goals if not goal.request_id])


async def is_at_work(backend: Backend, names: Names, managers: Collection[str], request_id: str) -> bool:
    """Whether an agent has something to do. Without it, the request waits for the person: for an answer, or for a merge."""
    overview = await backend.records.overview(request_id)
    members = overview.members
    if overview.requests[0].status == "stopped":
        return False
    if not _rests_for(SETTLED, members):
        return True
    for member in members:
        if member.agent.role not in managers:
            if member.is_open:
                return True
        elif member.agent.status != "done":  # a message stays in the mailbox until the manager's turn about it is over
            if member.task.status == "waiting" or await backend.bus.has_messages(names.mailbox(member.agent.id)):
                return True
    return False


def full(now: Standing, backlog: Backlog) -> str:
    """Why no goal can start, or nothing."""
    if len(now.at_work) >= backlog.at_once:
        return f"{len(now.at_work)} of {backlog.at_once} at work"
    if len(now.waiting_for_person) >= MOST_WAITING:
        return f"{len(now.waiting_for_person)} goals wait for you, and {MOST_WAITING} is the most"
    return ""


async def go_on(project: Project, backend: Backend, names: Names, managers: Collection[str]) -> list[str]:
    """Everything that work without a person needs now and then. Returns the request it started, if any."""
    await send_held(project, backend, names)
    started = await start_next(project, backend, names, managers)
    await tell_limit_reached(project, backend, names)
    await tell_what_rests(backend, names, managers)
    return started


async def start_next(project: Project, backend: Backend, names: Names, managers: Collection[str]) -> list[str]:
    """Start the next goal if there is room. Returns the new request, if any."""
    backlog = project.backlog
    if backlog is None or await over_limit(project, backend.records):
        return []
    now = await standing(backend, names, managers)
    if not now.next or full(now, backlog):
        return []
    request_id = new_id("req")
    manager = Agent(id=new_id(token(backlog.target)), request_id=request_id, role=backlog.target, branch=f"{request_id}/main")
    seen = [goal.request_id for goal in now.at_work + now.waiting_for_person]
    task = await backend.records.start_goal(now.next[0].number, manager, Task(manager.id, "", {"channel": "backlog"}), seen)
    if task is None:
        return []
    await send_saved(backend, names, managers, task)
    return [request_id]


async def tell_what_rests(backend: Backend, names: Names, managers: Collection[str]) -> None:
    """Work that nobody watches must not stop unseen. Once it rests, the person hears which pull requests wait for them if
    no agent said so, or that it stopped without a result."""
    overview = await backend.records.overview()
    for request in overview.requests:
        if not request.by_itself or request.status in ("done", "stopped"):
            continue
        members = [member for member in overview.members if member.agent.request_id == request.id]
        if not _rests_for(AT_REST, members) or await is_at_work(backend, names, managers, request.id):
            continue
        last = max((run for member in members for run in member.runs), key=lambda run: run.started_at)
        boss = next(member for member in members if member.agent.manager_id is None)
        messages = await backend.records.messages([request.id])
        text, asks = _unsaid(boss, members, open_pulls(overview, members), messages)
        if text:
            notice = Message(request.id, boss.agent.id, PERSON, text, expects_reply=asks, id=f"msg-rest-{last.id}")
            await tell_person_once(backend, names, notice)


def _rests_for(time: timedelta, members: list[Member]) -> bool:
    """Whether the last run ended at least this long ago. Before the first one, nothing rests."""
    runs = [run for member in members for run in member.runs]
    if not runs or any(run.result is None for run in runs):
        return False
    return datetime.now(UTC) - max(run.started_at + timedelta(seconds=run.seconds or 0) for run in runs) >= time


def open_pulls(overview: Overview, members: list[Member]) -> list[Pull]:
    """Those that can be merged: one that is held did not pass."""
    ids = {member.agent.id for member in members}
    return [pull for pull in overview.open_pulls if pull.agent_id in ids and not pull.is_held and not pull.is_gone]


def _unsaid(boss: Member, members: list[Member], pulls: list[Pull], messages: list[Message]) -> tuple[str, bool]:
    """What the person was not told, and whether it needs an answer."""
    said = [boss.task.result, *(message.text for message in messages if message.recipient == PERSON)]
    untold = [
        pull.url for pull in pulls if pull.is_for_person and not any(re.search(rf"{re.escape(pull.url)}(?!\d)", text) for text in said)
    ]
    if untold:
        return "Waiting for you to merge:\n" + "\n".join(f"- {url}" for url in untold), False
    if pulls or boss.agent.status == "blocked" or unanswered(members, messages):
        return "", False
    return "This work stopped without a result, a question or a pull request to merge. Write here what to do, such as: go on.", True


def unanswered(members: list[Member], messages: list[Message]) -> dict[str, str]:
    """The open questions, without those that no longer wait: the person answered the request's manager instead, or the agent has
    finished without an answer."""
    boss = next(member for member in members if member.agent.manager_id is None)
    told_boss = [i for i, message in enumerate(messages) if message.can_answer and message.recipient == boss.agent.id]
    questions = open_questions(messages[told_boss[-1] + 1 if told_boss else 0 :])
    done = {member.agent.id for member in members if member.agent.status == "done"}
    return {agent_id: text for agent_id, text in questions.items() if agent_id not in done}


def waits_for(request_id: str, overview: Overview, messages: list[Message]) -> str:
    """What the person has to do for a goal that is not at work, in a few words."""
    members = [member for member in overview.members if member.agent.request_id == request_id]
    boss = next(member for member in members if member.agent.manager_id is None)
    if any(request.id == request_id and request.status == "stopped" for request in overview.requests):
        return "stopped by a person: write in its thread to go on"
    if questions := unanswered(members, messages):
        return f"asks: {first_line(list(questions.values())[-1], 200)}"
    pulls = open_pulls(overview, members)
    if for_person := [pull.url for pull in pulls if pull.is_for_person]:
        return f"merge {', '.join(for_person)}"
    if boss.agent.status == "blocked":
        return f"blocked: {first_line(boss.task.result, 200)}"
    return "nothing: VD merges its pull requests once their checks pass" if pulls else "stopped without a result"
