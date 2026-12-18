"""The message envelope: the fixed core shape every bus message takes.

Only ``payload`` changes from one type to another, and types come from a short fixed list.
Every task carries ``reply_to`` (the sender's job mailbox) so done, blocked and replies find
their way back along any chain, and ``branch`` (the team branch for the assignment, R23).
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
    "human.question",
    "human.answer",
    "mail.waiting",
]


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Envelope(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str = Field(default_factory=lambda: new_id("msg"))
    type: MessageType
    request_id: str
    task_id: str | None = None
    from_: str = Field(alias="from")
    to: str
    sent_at: str = Field(default_factory=now)
    reply_to: str | None = None
    scope: str | None = None
    branch: str | None = None
    depth: int = 0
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
    agent: str
    job: str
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
