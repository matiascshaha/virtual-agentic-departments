"""Derived names and addresses (R27). Users never write addresses by hand.

Everything comes from the project name plus agent, request and scope names.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def token(value: str) -> str:
    """Make a value safe as one NATS subject token or stream/bucket name part."""
    cleaned = _UNSAFE.sub("-", value).strip("-")
    return cleaned or "x"


@dataclass(frozen=True)
class JobKey:
    """A job: one agent's piece of a request. Sessions and leases are keyed by it (R32)."""

    request_id: str
    scope: str
    agent: str  # a manager role, or a worker role and a label the code made, such as worker.api-1a2b3c4d5e (R46)

    def __str__(self) -> str:
        return f"{self.request_id}/{self.scope}/{self.agent}"

    @classmethod
    def parse(cls, value: str) -> JobKey:
        request_id, scope, agent = value.split("/", 2)
        return cls(request_id, scope, agent)

    @property
    def tokens(self) -> str:
        return f"{token(self.request_id)}.{token(self.scope)}.{token(self.agent)}"

    @property
    def digest(self) -> str:
        return hashlib.sha256(str(self).encode()).hexdigest()[:16]

    @property
    def session_id(self) -> str:
        """A stable session id, so a job resumes the same session wherever it runs."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"vdept:{self}"))

    @property
    def role(self) -> str:
        return self.agent.split(".", 1)[0]

    @property
    def label(self) -> str:
        return self.agent.partition(".")[2]


@dataclass(frozen=True)
class Names:
    project: str

    @property
    def prefix(self) -> str:
        return f"vd.{token(self.project)}"

    @property
    def stream_prefix(self) -> str:
        return "VD_" + token(self.project).upper().replace("-", "_")

    # Topics
    def requests(self, manager_role: str) -> str:
        return f"{self.prefix}.requests.{token(manager_role)}"

    def tasks(self, role: str) -> str:
        return f"{self.prefix}.agent.{token(role)}.tasks"

    def mail_notices(self, manager_role: str) -> str:
        return f"{self.prefix}.requests.{token(manager_role)}_mail"  # agent names have no underscore

    def mailbox(self, job: JobKey) -> str:
        return f"{self.prefix}.job.{job.tokens}"

    @property
    def humans_outbox(self) -> str:
        return f"{self.prefix}.humans.outbox"

    @property
    def events(self) -> str:
        return f"{self.prefix}.events"

    # Streams, buckets
    @property
    def work_stream(self) -> str:
        return f"{self.stream_prefix}_WORK"

    @property
    def mail_stream(self) -> str:
        return f"{self.stream_prefix}_MAIL"

    @property
    def humans_stream(self) -> str:
        return f"{self.stream_prefix}_HUMANS"

    @property
    def events_stream(self) -> str:
        return f"{self.stream_prefix}_EVENTS"

    @property
    def lease_bucket(self) -> str:
        return f"{self.stream_prefix}_LEASES"

    @property
    def jobs_bucket(self) -> str:
        return f"{self.stream_prefix}_JOBS"

    @property
    def session_bucket(self) -> str:
        return f"{self.stream_prefix}_SESSIONS"

    # Consumers
    def role_consumer(self, role: str) -> str:
        return f"role-{token(role)}"

    def requests_consumer(self, role: str) -> str:
        return f"requests-{token(role)}"

    def mail_notices_consumer(self, role: str) -> str:
        return f"mail-{token(role)}"

    def mailbox_consumer(self, job: JobKey) -> str:
        return f"job-{job.digest}"

    # Images and deployments (used by build and generate)
    def image(self, registry: str, agent: str, version: str) -> str:
        return f"{registry.rstrip('/')}/{token(self.project)}-{token(agent)}:{version}"

    def deployment(self, agent: str) -> str:
        return f"{token(self.project)}-{token(agent)}"
