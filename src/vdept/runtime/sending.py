"""Sending messages: tasks to a role's queue, and mail to one agent's mailbox.

A message says that something happened. How things stand is in the records (R48), so a task's
message holds only ids, and a task that was saved but not sent goes out later.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection

from ..backends.base import Backend
from ..messages.envelope import Envelope
from ..messages.naming import Names
from ..records.base import Task

NOTICE_RETRY_DELAYS = (0.5, 2.0, 5.0)

log = logging.getLogger("vdept")


async def send_task(backend: Backend, names: Names, task: Task) -> None:
    """Tell the role's machines that a saved task is waiting."""
    agent = await backend.records.get_agent(task.agent_id)
    ids = dict(request_id=agent.request_id, agent_id=agent.id, task_id=task.id, to=agent.role)
    if agent.manager_id is None:
        subject, env = names.requests(agent.role), Envelope(type="request.new", from_="human", **ids)
    else:
        sender = await backend.records.get_agent(agent.manager_id)
        subject, env = names.tasks(agent.role), Envelope(type="task.assigned", from_=sender.role, reply_to=sender.id, **ids)
    await backend.bus.publish(subject, env.to_bytes())
    await backend.records.mark_sent(task.id)


async def send_unsent(backend: Backend, names: Names) -> None:
    """Send the tasks whose sender crashed, or could not reach the bus, after saving them."""
    for task in await backend.records.unsent():
        await send_task(backend, names, task)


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


async def _notify_manager(backend: Backend, names: Names, managers: Collection[str], agent_id: str) -> None:
    agent = await backend.records.get_agent(agent_id)
    if agent and agent.role in managers and agent.status != "done":
        notice = Envelope(type="mail.waiting", request_id=agent.request_id, agent_id=agent_id, from_="mailbox", to=agent.role)
        await backend.bus.publish(names.mail_notices(agent.role), notice.to_bytes())
