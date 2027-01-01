"""The terminal channel adapter: the local stand-in for Slack.

It follows the one adapter contract (R31): a channel message becomes a bus task for the
target manager, and messages for people on humans.outbox come back to the channel. What the
person writes next goes to the same request's manager (R47), or to the agent they name.
"""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator, Collection
from contextlib import aclosing
from pathlib import Path

from ..backends.base import Backend, Bus
from ..messages.envelope import Envelope, new_id
from ..messages.naming import Names, token
from ..records.base import PERSON, Agent, Message, Task, note_id
from ..runtime.sending import send_saved

HELLO = "req-hello-"  # how a request begins that greets a channel (R78). The channel follows, so there is one for each


class NoSuchAgent(Exception):
    pass


def conversation() -> str:
    """In a terminal a conversation is a folder: the latest request sent from it is the one to follow up on."""
    return f"terminal:{socket.gethostname().split('.')[0]}:{Path.cwd()}"


async def send_request(
    backend: Backend,
    names: Names,
    target: str,
    text: str,
    channel: str = "cli",
    conversation: str | None = None,
    request_id: str | None = None,
    by_itself: bool = False,
    model: str | None = None,
    instead_of: str | None = None,
) -> str:
    """Start a request. With the id of one that already started, nothing happens. ``by_itself``: nobody asked for it right now, so
    it waits when the daily limit is reached (R62). ``instead_of``: the request that it replaces, because
    a person asked for that. What kept an eye on the old one then looks at this one, and it counts as started by itself if that did."""
    manager, task = new_request(target, text, channel, request_id)
    if await backend.records.create_request(text, manager, task, conversation, by_itself, model, instead_of):
        await send_saved(backend, names, (), task)
    return manager.request_id


def new_request(target: str, text: str, channel: str, request_id: str | None = None) -> tuple[Agent, Task]:
    """A request's first manager and its task, not saved yet."""
    request_id = request_id or new_id("req")
    manager = Agent(id=new_id(token(target)), request_id=request_id, role=target, branch=f"{request_id}/main")
    return manager, Task(manager.id, text, {"channel": channel})


async def send_reply(
    backend: Backend, names: Names, managers: Collection[str], to: str, text: str, message_id: str | None = None, can_answer: bool = True
) -> tuple[Agent, bool]:
    """Send what the person writes to an agent, or to a request's manager. Returns the agent, and whether it
    had finished and now goes on. With ``can_answer`` False it leaves open what the agent asked."""
    records = backend.records
    message_id = message_id or new_id("msg")
    agent = await records.first_manager(to) or await records.get_agent(to)
    if agent is None:
        raise NoSuchAgent(f"There is no agent or request {to!r}. Copy the id as it was shown.")
    saved = await records.add_message(Message(agent.request_id, PERSON, agent.id, text, expects_reply=can_answer, id=message_id))
    await send_saved(backend, names, managers, saved)
    if note := await records.get_message(note_id(message_id)):  # a stopped request goes on, and its manager may not be running
        await send_saved(backend, names, managers, note)
    return agent, isinstance(saved, Task)


async def outbox(bus: Bus, names: Names, request_id: str | None = None, from_start: bool = False) -> AsyncIterator[Envelope]:
    async with aclosing(bus.subscribe(names.humans_outbox, from_start=from_start)) as messages:
        async for data in messages:
            env = Envelope.from_bytes(data)
            if request_id is None or env.request_id == request_id:
                yield env


def render(env: Envelope) -> str:
    p = env.payload
    if env.type == "pull.news":
        return p["text"]
    if env.type == "human.question":
        text = p.get("text", "")
        if files := p.get("files"):
            text += f"\n(With {', '.join(files)}. Files are shown in Slack only.)"
        if p.get("expects_reply"):
            text += "".join(f"\n  - {option}" for option in p.get("options") or [])
            return f'[{env.request_id}] {env.from_} asks:\n{text}\n  reply with: vd reply --to {env.reply_to} "..."'
        return f"[{env.request_id}] {env.from_}: {text}"
    status = env.type.removeprefix("task.")
    if not p.get("summary"):  # the manager has said everything in a message before this
        return f"[{env.request_id}] {status.capitalize()}."
    return f"[{env.request_id}] {env.from_} reports {status}:\n{p.get('summary', '')}"


def is_final(env: Envelope) -> bool:
    """The entry manager's done closes the request for the person."""
    return env.type == "task.done" and env.to == "human"
