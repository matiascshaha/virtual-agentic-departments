"""Manager jobs: their records, and the mail sent to them."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from pydantic import BaseModel, Field

from ..backends.base import Backend
from ..messages.envelope import Envelope
from ..messages.naming import JobKey, Names, token

NOTICE_RETRY_DELAYS = (0.5, 2.0, 5.0)

log = logging.getLogger("vdept")


class JobRecord(BaseModel):
    """A manager job in the job registry, so another copy can take it over (R22)."""

    job: str
    role: str
    reply_to: str | None  # parent job address; None means the person on the channel
    depth: int = 0
    branch: str
    base_branch: str | None = None
    spec: str = ""
    status: Literal["open", "closed"] = "open"
    reports: list[str] = Field(default_factory=list)  # every job this manager started
    open_tasks: dict[str, str] = Field(default_factory=dict)  # task id to job, until the job reports back
    failed_starts: int = 0  # times in a row its workspace could not be prepared

    @property
    def open_jobs(self) -> set[str]:
        return set(self.open_tasks.values())

    def add_task(self, task_id: str, job: str) -> None:
        if job not in self.reports:
            self.reports.append(job)
        self.open_tasks[task_id] = job

    def to_bytes(self) -> bytes:
        return self.model_dump_json().encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> JobRecord:
        return cls.model_validate_json(data)


async def send_to_job(backend: Backend, names: Names, job: str, env: Envelope) -> None:
    """Put a message in a job's mailbox, and tell its manager. Autoscalers watch role queues, not mailboxes."""
    address = JobKey.parse(job)
    key = JobKey(token(address.request_id), token(address.scope), token(address.agent))
    await backend.bus.publish(names.mailbox(key), env.to_bytes())
    for delay in NOTICE_RETRY_DELAYS:
        try:
            return await _notify_manager(backend, names, key)
        except Exception as e:
            log.warning("could not tell the manager of %s about its mail; trying again: %s", key, e)
            await asyncio.sleep(delay)
    await _notify_manager(backend, names, key)


async def notify_about_waiting_mail(backend: Backend, names: Names) -> None:
    """Mail stored by a version that sent no notices would otherwise wait for the manager's next message."""
    for job in await backend.jobs.keys():
        key = JobKey.parse(job)
        if await backend.bus.has_messages(names.mailbox(key)):
            await _notify_manager(backend, names, key)


async def _notify_manager(backend: Backend, names: Names, key: JobKey) -> None:
    data = await backend.jobs.get(str(key))  # only manager jobs have a record
    if data and JobRecord.from_bytes(data).status == "open":
        notice = Envelope(type="mail.waiting", request_id=key.request_id, from_="mailbox", to=key.role, payload={"job": str(key)})
        await backend.bus.publish(names.mail_notices(key.role), notice.to_bytes())
