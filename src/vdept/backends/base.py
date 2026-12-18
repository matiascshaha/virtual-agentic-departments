"""Small pluggable interfaces behind the bus, leases and blob storage.

R11: the bus sits behind a small interface so backends are pluggable. NATS JetStream ships
first; the in-memory backend is for tests and single-process runs.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from ..records.base import Records

LEASE_TTL_SECONDS = 30.0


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


class LeaseLock(Protocol):
    """One owner per key: a repo being merged into, or a pull request being reviewed. Leases expire unless renewed."""

    async def acquire(self, key: str, owner: str) -> bool: ...

    async def renew(self, key: str, owner: str) -> bool: ...

    async def release(self, key: str, owner: str) -> None: ...

    async def holder(self, key: str) -> str | None: ...


class BlobStore(Protocol):
    async def put(self, name: str, data: bytes) -> None: ...

    async def get(self, name: str) -> bytes | None: ...


@dataclass
class Backend:
    bus: Bus
    leases: LeaseLock
    blobs: BlobStore
    records: Records

    async def close(self) -> None:
        closer = getattr(self.bus, "close", None)
        if closer:
            await closer()
        await self.records.aclose()
