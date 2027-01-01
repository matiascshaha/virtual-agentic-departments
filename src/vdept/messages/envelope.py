"""The message envelope: the fixed core shape every bus message takes.

Types come from a short fixed list. A message about a task, or to an agent, holds only ids, because the
task and the text are in the records (R48): ``agent_id`` is the agent that gets it. ``reply_to`` is the id of the agent
that sent the message, so answers find their way back along any chain.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MessageType = Literal[
    "request.new",
    "task.assigned",
    "task.done",
    "task.blocked",
    "message.new",
    "human.question",
    "mail.waiting",
    "scope.open",
    "pull.news",
]


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Envelope(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str = Field(default_factory=lambda: new_id("msg"))
    type: MessageType
    request_id: str
    agent_id: str | None = None
    task_id: str | None = None
    message_id: str | None = None
    from_: str = Field(alias="from")
    to: str
    sent_at: str = Field(default_factory=now)
    reply_to: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def to_bytes(self) -> bytes:
        return self.model_dump_json(by_alias=True).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> Envelope:
        return cls.model_validate_json(data)


EventType = Literal["started", "done", "blocked", "failed", "turn"]


class Event(BaseModel):
    """What runners publish on the events topic (R36).

    started, done, blocked and failed are task states; turn is one message a manager handled.
    """

    type: EventType
    agent: str  # the role
    job: str  # the agent's id
    name: str = ""
    request_id: str
    task_id: str | None = None
    copy_id: str
    cost_usd: float = 0.0
    summary: str = ""
    at: str = Field(default_factory=now)

    def to_bytes(self) -> bytes:
        return self.model_dump_json().encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> Event:
        return cls.model_validate_json(data)
