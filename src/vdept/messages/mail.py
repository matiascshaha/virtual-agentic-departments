from __future__ import annotations

from ..backends.base import Backend
from .envelope import Envelope
from .naming import JobKey, Names


async def send_to_job(backend: Backend, names: Names, job: str, env: Envelope) -> None:
    """Put a message in a job's mailbox. Autoscalers watch role queues, not mailboxes, so a manager's queue gets a notice too."""
    key = JobKey.parse(job)
    await backend.bus.publish(names.mailbox(key), env.to_bytes())
    is_manager_job = await backend.jobs.get(job) is not None
    if is_manager_job:
        notice = Envelope(type="mail.waiting", request_id=key.request_id, from_=env.from_, to=key.role, payload={"job": job})
        await backend.bus.publish(names.tasks(key.role), notice.to_bytes())
