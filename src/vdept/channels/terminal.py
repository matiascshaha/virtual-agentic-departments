"""The terminal channel adapter: the local stand-in for Slack.

It follows the one adapter contract (R31): a channel message becomes a bus task for the
target manager, and messages for people on humans.outbox come back to the channel. A
person's reply goes to the mailbox of the agent that asked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import aclosing

from ..backends.base import Backend, Bus
from ..messages.envelope import Envelope, new_id
from ..messages.naming import Names, token
from ..records.base import Agent, Task
from ..runtime.sending import send_task, send_to_agent


class NoSuchAgent(Exception):
    pass


async def send_request(backend: Backend, names: Names, target: str, text: str, channel: str = "cli") -> str:
    request_id = new_id("req")
    manager = Agent(id=new_id(token(target)), request_id=request_id, role=target, branch=f"{request_id}/main")
    task = Task(manager.id, text, {"channel": channel})
    await backend.records.create_request(text, manager, task)
    await send_task(backend, names, task)
    return request_id


async def send_answer(backend: Backend, names: Names, managers: Collection[str], agent_id: str, text: str) -> None:
    agent = await backend.records.get_agent(agent_id)
    if agent is None:
        raise NoSuchAgent(f"There is no agent {agent_id!r}. Copy the id shown with the question.")
    env = Envelope(type="human.answer", request_id=agent.request_id, from_="human", to=agent.role, payload={"text": text})
    await send_to_agent(backend, names, managers, agent_id, env)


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
            return f'[{env.request_id}] {env.from_} asks:\n{text}\n  reply with: vd reply {env.reply_to} "..."'
        return f"[{env.request_id}] {env.from_}: {text}"
    status = env.type.removeprefix("task.")
    return f"[{env.request_id}] {env.from_} reports {status}:\n{p.get('summary', '')}"


def is_final(env: Envelope) -> bool:
    """The entry manager's done closes the request for the person."""
    return env.type == "task.done" and env.to == "human"
