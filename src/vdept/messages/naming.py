"""Derived names and addresses (R27). Users never write addresses by hand.

Everything comes from the project name plus the name of a role or the id of an agent.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def token(value: str) -> str:
    """Make a value safe as one NATS subject token or stream/bucket name part."""
    cleaned = _UNSAFE.sub("-", value).strip("-")
    return cleaned or "x"


def session_id(agent_id: str) -> str:
    """A stable session id, so an agent goes on with the same session wherever it runs (R32)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"vdept:{agent_id}"))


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

    def mailbox(self, agent_id: str) -> str:
        return f"{self.prefix}.job.{token(agent_id)}"

    @property
    def humans_outbox(self) -> str:
        return f"{self.prefix}.humans.outbox"

    @property
    def events(self) -> str:
        return f"{self.prefix}.events"

    @property
    def new_repos(self) -> str:
        """Asked and answered at once, so it is in no stream."""
        return f"{self.prefix}.github.new_repos"

    def listening(self, manager_role: str) -> str:
        """The same, for what to do with the new messages of a channel (R79)."""
        return f"{self.prefix}.listening.{token(manager_role)}"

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
    def schema(self) -> str:
        """The project's own schema in the database (R48)."""
        return f"vd_{token(self.project).lower()}"

    # Consumers
    def role_consumer(self, role: str) -> str:
        return f"role-{token(role)}"

    def requests_consumer(self, role: str) -> str:
        return f"requests-{token(role)}"

    def mail_notices_consumer(self, role: str) -> str:
        return f"mail-{token(role)}"

    def mailbox_consumer(self, agent_id: str) -> str:
        return f"job-{token(agent_id)}"

    # Images and deployments (used by build and generate)
    def image(self, registry: str, agent: str, version: str) -> str:
        return f"{registry.rstrip('/')}/{token(self.project)}-{token(agent)}:{version}"

    def deployment(self, agent: str) -> str:
        return f"{token(self.project)}-{token(agent)}"
