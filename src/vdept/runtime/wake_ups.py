"""Waking a manager that stopped too early (R65).

A manager sleeps until a message comes: a report, the news that a pull request was merged, or an answer. When it ends its turn with its
scope open and no such message on its way, nothing would ever wake it. Then VD does, a few times in a row at most.
"""

from __future__ import annotations

from ..messages.envelope import Envelope
from ..records.base import PERSON, Agent, Message, Task
from .criteria import check_criteria
from .pull_news import waits_for_answer
from .pull_requests import open_pulls
from .shared import Outcome, Runtime, Turn, log

MOST_WAKE_UPS = 3  # in a row, without anything else that woke it in between


async def has_something_coming(rt: Runtime, me: Agent, reading: str | None = None) -> bool:
    """Whether something will wake this manager: the report of an agent, a pull request that can be merged, an answer, or a message it has not
    read yet. ``reading`` is the id of the one that it is handling now."""
    managers, team = rt.registry.managers(), await rt.records.team(me.id)
    for member in team:
        agent = member.agent
        if not member.is_open:
            continue
        # A manager below that is blocked waits for this one, unless its answer is on the way.
        if agent.role not in managers or agent.status != "blocked" or await rt.backend.bus.has_messages(rt.names.mailbox(agent.id)):
            return True
    # Its agent could not fix what was found on it, and reported that. One that this manager let through is as good as it gets.
    stuck = {member.agent.id for member in team if member.agent.status == "blocked"}
    pulls = await open_pulls(rt, me.request_id, me.id, *(member.agent.id for member in team))
    for pull in pulls:
        if pull.is_held or (pull.has_passed and pull.agent_id in stuck):
            continue
        if pull.agent_id != me.id or not await waits_for_answer(rt, me, pull):
            return True
    messages = await rt.records.messages([me.request_id])
    if any(message.recipient == me.id and not message.is_read and message.id != reading for message in messages):
        return True
    for other in _asked(messages, me.id, {member.agent.id: member.agent.status != "done" for member in team}):
        agent = await rt.records.get_agent(other)  # None for the person
        if agent is None or agent.status != "done":
            return True
    return False


def _asked(messages: list[Message], me: str, team: dict[str, bool]) -> set[str]:
    """Who still has to answer this manager, or answer an agent of its team that can go on once it hears from the person. ``team`` says
    which of them can. What the team itself owes an answer to is not here: its reports tell."""
    open_questions: set[tuple[str, str]] = set()
    for message in messages:
        if message.sender == PERSON and not message.can_answer:
            continue
        if message.expects_reply and message.recipient not in team:
            if message.sender == me or (message.recipient == PERSON and team.get(message.sender)):
                open_questions.add((message.sender, message.recipient))
        if message.sender == PERSON and message.recipient == me:
            open_questions = {question for question in open_questions if question[1] != PERSON}  # it can be about any of them
        else:
            open_questions.discard((message.recipient, message.sender))
    return {asked for _, asked in open_questions}


def count(env: Envelope) -> int:
    """How many times in a row the manager was woken, up to this message."""
    return env.payload["count"] if env.type == "scope.open" else 0


async def wake(rt: Runtime, me: Agent, task: Task, before: int) -> str:
    """Returns the id of the message."""
    payload = {"task_id": task.id, "count": before + 1}
    env = Envelope(type="scope.open", request_id=me.request_id, agent_id=me.id, from_="vd", to=me.role, payload=payload)
    await rt.send_to_agent(me.id, env)
    return env.id


def words(env: Envelope, me: Agent) -> str:
    who = "your manager" if me.manager_id else "the person"
    return (
        "You ended your turn, but your scope is not finished and nothing is coming that would wake you: no agent of yours is at work, no "
        f"pull request can be merged, and no answer is due. This is time {count(env)} of {MOST_WAKE_UPS} in a row that VD wakes you.\n\n"
        "Run check_criteria to see what is missing on main, and take the next step: assign it, delegate it or do it yourself. When "
        f"everything is there, call finish with done. If only {who} can move it on, call finish with blocked and say exactly what you need."
    )


async def give_up(turn: Turn) -> Outcome:
    """What is reported when waking the manager did not help."""
    try:
        _, found = await check_criteria(turn)
    except Exception as e:  # the report matters more than what it says about the criteria
        log.warning("%s: could not check the criteria: %s", turn.me.id, e)
        found = f"They could not be checked: {e}"
    return Outcome(
        "blocked",
        f"This work is not finished, and it stopped: its manager was woken {MOST_WAKE_UPS} times in a row and found no next step.\n\n"
        f"The success criteria now:\n{found}\n\nSay what to do, such as: go on.",
    )
