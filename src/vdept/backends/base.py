"""The small pluggable interface behind the bus.

R11: the bus sits behind a small interface so backends are pluggable. NATS JetStream ships
first; the in-memory backend is for tests and single-process runs.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ..records.base import Records


class NobodyAnswers(Exception):
    pass


class Delivery(Protocol):
    data: bytes
    num_delivered: int

    async def ack(self) -> None: ...

    async def nak(self, delay: float = 0.0) -> None: ...

    async def in_progress(self) -> None: ...


class Bus(Protocol):
    async def setup(self) -> None:
        """Create every topic. Safe to run more than once."""

    async def publish(self, subject: str, data: bytes) -> None: ...

    async def pull(self, subject: str, durable: str, timeout: float) -> Delivery | None:
        """Take one message. Pullers sharing ``durable`` split the messages between them.

        Pulling is atomic: two pullers never get the same message (R20).
        """

    def subscribe(self, subject: str, from_start: bool = False) -> AsyncIterator[bytes]:
        """Every message on ``subject`` (each subscriber gets its own copy)."""

    async def ensure_consumer(self, subject: str, durable: str) -> None:
        """Create the ``durable`` queue on ``subject`` before anyone pulls, so its backlog can be watched."""

    async def has_messages(self, subject: str) -> bool:
        """Whether a task or mailbox ``subject`` holds a message nobody has acknowledged yet."""

    async def delete_consumer(self, subject: str, durable: str) -> None: ...

    async def ask(self, subject: str, data: bytes, timeout: float) -> bytes:
        """The answer of a process that serves ``subject``. Nothing is kept: raises ``NobodyAnswers`` when there is none in time."""

    async def serve(self, subject: str, answer: Callable[[bytes], Awaitable[bytes]]) -> None:
        """Answer what is asked on ``subject``, until it is cancelled. Of several that serve it, one gets each question."""


@dataclass
class Backend:
    bus: Bus
    records: Records

    async def close(self) -> None:
        closer = getattr(self.bus, "close", None)
        if closer:
            await closer()
        await self.records.aclose()
