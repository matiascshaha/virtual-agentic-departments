"""The terminal channel adapter: the local stand-in for Slack.

It follows the one adapter contract (R31): a channel message becomes a bus task for the
target manager, and messages for people on humans.outbox come back to the channel. A
person's reply is published to the inbox of the job that asked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from ..backends.base import Backend, Bus
from ..messages.envelope import Envelope, new_id
from ..messages.mail import send_to_job
from ..messages.naming import JobKey, Names


async def send_request(bus: Bus, names: Names, target: str, text: str, channel: str = "cli") -> str:
    request_id = new_id("req")
    env = Envelope(type="request.new", request_id=request_id, from_="human", to=target, payload={"text": text, "channel": channel})
    await bus.publish(names.requests(target), env.to_bytes())
    return request_id


async def send_answer(backend: Backend, names: Names, job: str, text: str) -> None:
    key = JobKey.parse(job)
    env = Envelope(type="human.answer", request_id=key.request_id, from_="human", to=key.role, scope=key.scope, payload={"text": text})
    await send_to_job(backend, names, job, env)


async def outbox(bus: Bus, names: Names, request_id: str | None = None, from_start: bool = False) -> AsyncIterator[Envelope]:
    async for data in bus.subscribe(names.humans_outbox, from_start=from_start):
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
    return env.type == "task.done" and env.to == "human" and (env.scope or "main") == "main"
