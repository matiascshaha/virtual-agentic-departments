"""The terminal channel adapter: the local stand-in for Slack.

It follows the one adapter contract (R31): a channel message becomes a bus task for the
target manager, and messages for people on humans.outbox come back to the channel. What the
person writes next goes to the same request's manager (R47), or to the agent they name.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import AsyncIterator, Collection
from contextlib import aclosing
from pathlib import Path

from ..backends.base import Backend, Bus
from ..messages.envelope import Envelope, new_id
from ..messages.naming import Names, token
from ..records.base import PERSON, Agent, Message, NobodyReads, Task
from ..runtime.sending import send_message, send_task

log = logging.getLogger("vdept")


class NobodyToTell(Exception):
    """There is no agent that would read this message."""


def conversation() -> str:
    """In a terminal a conversation is a folder: the latest request sent from it is the one to follow up on."""
    return f"terminal:{socket.gethostname().split('.')[0]}:{Path.cwd()}"


async def send_request(
    backend: Backend, names: Names, target: str, text: str, channel: str = "cli", conversation: str | None = None
) -> str:
    request_id = new_id("req")
    manager = Agent(id=new_id(token(target)), request_id=request_id, role=target, branch=f"{request_id}/main")
    task = Task(manager.id, text, {"channel": channel})
    await backend.records.create_request(text, manager, task, conversation)
    await send_task(backend, names, task)
    return request_id


async def send_reply(backend: Backend, names: Names, managers: Collection[str], to: str, text: str) -> tuple[Agent, bool]:
    """Send what the person writes to an agent, or to a request's manager. Returns the agent, and whether its request
    had finished and is now open again."""
    records = backend.records
    agent = await records.first_manager(to) or await records.get_agent(to)
    if agent is None:
        raise NobodyToTell(f"There is no agent or request {to!r}. Copy the id as it was shown.")
    message = Message(agent.request_id, PERSON, agent.id, text)
    try:
        is_reopened = await records.follow_up(message)
    except NobodyReads as e:
        raise NobodyToTell(
            f"Not sent: {agent.id} has finished and would not read it. Write to the manager of its request with --to {agent.request_id}."
        ) from e
    try:
        await send_message(backend, names, managers, message)
    except Exception:
        log.exception("the message is saved, but could not be sent yet; a running manager sends it later")
    return agent, is_reopened


async def outbox(bus: Bus, names: Names, request_id: str | None = None, from_start: bool = False) -> AsyncIterator[Envelope]:
    async with aclosing(bus.subscribe(names.humans_outbox, from_start=from_start)) as messages:
        async for data in messages:
            env = Envelope.from_bytes(data)
            if request_id is None or env.request_id == request_id:
                yield env


def render(env: Envelope) -> str:
    p = env.payload
    if env.type == "human.question":
        text = p.get("text", "")
        if p.get("expects_reply"):
            return f'[{env.request_id}] {env.from_} asks:\n{text}\n  reply with: vd reply --to {env.reply_to} "..."'
        return f"[{env.request_id}] {env.from_}: {text}"
    status = env.type.removeprefix("task.")
    return f"[{env.request_id}] {env.from_} reports {status}:\n{p.get('summary', '')}"


def is_final(env: Envelope) -> bool:
    """The entry manager's done closes the request for the person."""
    return env.type == "task.done" and env.to == "human"
