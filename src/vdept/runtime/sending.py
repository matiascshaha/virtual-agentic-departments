"""Sending messages: tasks to a role's queue, mail to one agent's mailbox, and messages to the person.

A message on the bus says that something happened. How things stand is in the records (R48), so it
holds only ids, and a task or message that was saved but not sent goes out later. Only a message to
the person carries its text, because a channel may not have the records.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection

from ..backends.base import Backend
from ..messages.envelope import Envelope
from ..messages.naming import Names
from ..records.base import GITHUB, PERSON, Message, Task

NOTICE_RETRY_DELAYS = (0.5, 2.0, 5.0)

log = logging.getLogger("vdept")

OUTAGE = "msg-outage-"  # how the id of a notice begins that says that work cannot go on right now


async def send_task(backend: Backend, names: Names, task: Task) -> None:
    """Tell the role's machines that a saved task is waiting."""
    agent = await backend.records.get_agent(task.agent_id)
    sender = await backend.records.get_agent(task.details.get("from") or agent.manager_id or PERSON)
    env = Envelope(
        type="task.assigned" if agent.manager_id else "request.new",
        request_id=agent.request_id,
        agent_id=agent.id,
        task_id=task.id,
        from_=sender.role if sender else GITHUB if task.details.get("from") == GITHUB else "human",
        to=agent.role,
        reply_to=sender and sender.id,
    )
    await backend.bus.publish(names.tasks(agent.role) if agent.manager_id else names.requests(agent.role), env.to_bytes())
    await backend.records.mark_sent(task.id)


async def send_message(backend: Backend, names: Names, managers: Collection[str], message: Message) -> None:
    """Send a saved message to the agent's mailbox or, if it is for the person, to their channel."""
    sender, recipient = [await backend.records.get_agent(who) for who in (message.sender, message.recipient)]
    from_ = sender.role if sender else GITHUB if message.sender == GITHUB else "human"
    common = dict(request_id=message.request_id, message_id=message.id, from_=from_)
    if recipient:
        env = Envelope(type="message.new", agent_id=recipient.id, to=recipient.role, reply_to=sender and sender.id, **common)
        await send_to_agent(backend, names, managers, recipient.id, env)
    else:
        payload = {"text": message.text, "expects_reply": message.expects_reply, "options": message.options, "model": message.model}
        if message.files:
            payload["files"] = [file.name for file in message.files]  # their content is in the records
        env = Envelope(type="human.question", to="human", reply_to=sender.id, payload=payload, **common)
        await backend.bus.publish(names.humans_outbox, env.to_bytes())
    await backend.records.mark_message_sent(message.id)


async def tell_person_once(backend: Backend, names: Names, message: Message) -> None:
    """Something VD itself has to say, in the name of an agent. The same id is told once, however often it is said."""
    if await backend.records.add_notice(message):
        await send_saved(backend, names, (), message)


async def send_saved(backend: Backend, names: Names, managers: Collection[str], item: Task | Message) -> None:
    """Send what was just saved. If that fails, a running manager sends it later."""
    try:
        if isinstance(item, Task):
            await send_task(backend, names, item)
        else:
            await send_message(backend, names, managers, item)
    except Exception:
        log.exception("could not send %s; it is saved, and goes out later", item.id)


async def send_unsent(backend: Backend, names: Names, managers: Collection[str]) -> None:
    """Send the tasks and messages whose sender crashed, or could not reach the bus, after saving them."""
    for task in await backend.records.unsent():
        await send_task(backend, names, task)
    for message in await backend.records.unsent_messages():
        await send_message(backend, names, managers, message)


async def send_to_agent(backend: Backend, names: Names, managers: Collection[str], agent_id: str, env: Envelope) -> None:
    """Put a message in an agent's mailbox. A manager also gets a notice: autoscalers watch role queues, not mailboxes."""
    await backend.bus.publish(names.mailbox(agent_id), env.to_bytes())
    for delay in NOTICE_RETRY_DELAYS:
        try:
            return await _notify_manager(backend, names, managers, agent_id)
        except Exception as e:
            log.warning("could not tell %s about its mail; trying again: %s", agent_id, e)
            await asyncio.sleep(delay)
    await _notify_manager(backend, names, managers, agent_id)


async def wake_manager(backend: Backend, names: Names, role: str) -> None:
    """Start a copy of a manager that has none while it is idle, by putting a notice about nothing where autoscalers look."""
    if not await backend.bus.has_messages(names.mail_notices(role)):
        notice = Envelope(type="mail.waiting", request_id="", from_="channel", to=role)
        await backend.bus.publish(names.mail_notices(role), notice.to_bytes())


async def _notify_manager(backend: Backend, names: Names, managers: Collection[str], agent_id: str) -> None:
    agent = await backend.records.get_agent(agent_id)
    if agent and agent.role in managers and agent.status != "done":
        notice = Envelope(type="mail.waiting", request_id=agent.request_id, agent_id=agent_id, from_="mailbox", to=agent.role)
        await backend.bus.publish(names.mail_notices(agent.role), notice.to_bytes())
