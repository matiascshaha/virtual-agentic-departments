"""In-memory backend with the same delivery semantics as JetStream.

Messages are kept in one log. Each durable consumer tracks its own acks, so pullers
sharing a durable split the work and different durables each see every message.
Unacked messages come back after ``ack_wait``; a nak with a delay holds them back.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from .base import LEASE_TTL_SECONDS, Backend


def subject_matches(pattern: str, subject: str) -> bool:
    p_parts, s_parts = pattern.split("."), subject.split(".")
    for i, p in enumerate(p_parts):
        if p == ">":
            return len(s_parts) > i
        if i >= len(s_parts) or (p != "*" and p != s_parts[i]):
            return False
    return len(p_parts) == len(s_parts)


@dataclass
class _Msg:
    seq: int
    subject: str
    data: bytes


@dataclass
class _Consumer:
    filter: str
    acked: set[int] = field(default_factory=set)
    inflight: dict[int, float] = field(default_factory=dict)  # seq -> redeliver at
    held: dict[int, float] = field(default_factory=dict)  # seq -> available at
    delivered: dict[int, int] = field(default_factory=dict)


class _MemoryDelivery:
    def __init__(self, bus: MemoryBus, consumer: _Consumer, msg: _Msg):
        self._bus, self._consumer, self._msg = bus, consumer, msg
        self.data = msg.data
        self.num_delivered = consumer.delivered[msg.seq]

    async def ack(self) -> None:
        self._consumer.inflight.pop(self._msg.seq, None)
        self._consumer.acked.add(self._msg.seq)

    async def nak(self, delay: float = 0.0) -> None:
        self._consumer.inflight.pop(self._msg.seq, None)
        if delay > 0:
            self._consumer.held[self._msg.seq] = time.monotonic() + delay
        await self._bus._wake()

    async def in_progress(self) -> None:
        if self._msg.seq in self._consumer.inflight:
            self._consumer.inflight[self._msg.seq] = time.monotonic() + self._bus.ack_wait


class MemoryBus:
    def __init__(self, ack_wait: float = 60.0, max_deliver: int = 0):
        self.ack_wait = ack_wait
        self.max_deliver = max_deliver  # 0 = unlimited
        self._log: list[_Msg] = []
        self._seq = itertools.count(1)
        self._consumers: dict[str, _Consumer] = {}
        self._settled: set[int] = set()  # acknowledged through a consumer that was since deleted
        self._cond = asyncio.Condition()

    async def setup(self) -> None:
        return None

    async def ensure_consumer(self, subject: str, durable: str) -> None:
        return None  # in memory, a queue exists from its first pull

    async def _wake(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def publish(self, subject: str, data: bytes) -> None:
        self._log.append(_Msg(next(self._seq), subject, data))
        await self._wake()

    def _next(self, c: _Consumer) -> tuple[_Msg | None, float | None]:
        now = time.monotonic()
        soonest: float | None = None
        for msg in self._log:
            if msg.seq in c.acked or msg.seq in self._settled or not subject_matches(c.filter, msg.subject):
                continue
            if self.max_deliver and c.delivered.get(msg.seq, 0) >= self.max_deliver:
                continue
            for table in (c.inflight, c.held):
                at = table.get(msg.seq)
                if at is not None and at > now:
                    soonest = at if soonest is None else min(soonest, at)
                    break
            else:
                return msg, None
        return None, soonest

    async def pull(self, subject: str, durable: str, timeout: float) -> _MemoryDelivery | None:
        c = self._consumers.setdefault(durable, _Consumer(filter=subject))
        deadline = time.monotonic() + timeout
        async with self._cond:
            while True:
                msg, soonest = self._next(c)
                if msg is not None:
                    c.held.pop(msg.seq, None)
                    c.inflight[msg.seq] = time.monotonic() + self.ack_wait
                    c.delivered[msg.seq] = c.delivered.get(msg.seq, 0) + 1
                    return _MemoryDelivery(self, c, msg)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                wait = remaining if soonest is None else min(remaining, max(soonest - time.monotonic(), 0.01))
                try:
                    await asyncio.wait_for(self._cond.wait(), wait)
                except TimeoutError:
                    pass

    async def subscribe(self, subject: str, from_start: bool = False) -> AsyncIterator[bytes]:
        index = 0 if from_start else len(self._log)
        while True:
            while index < len(self._log):
                msg = self._log[index]
                index += 1
                if subject_matches(subject, msg.subject):
                    yield msg.data
            async with self._cond:
                if index >= len(self._log):
                    await self._cond.wait()

    async def has_messages(self, subject: str) -> bool:
        acked = set().union(*(c.acked for c in self._consumers.values()))
        return any(msg.subject == subject and msg.seq not in acked for msg in self._log)

    async def delete_consumer(self, subject: str, durable: str) -> None:
        consumer = self._consumers.pop(durable, None)
        if consumer is not None:
            self._settled |= consumer.acked


class MemoryLeases:
    def __init__(self, ttl: float = LEASE_TTL_SECONDS):
        self.ttl = ttl
        self._leases: dict[str, tuple[str, float]] = {}

    def _live(self, key: str) -> tuple[str, float] | None:
        lease = self._leases.get(key)
        if lease and lease[1] > time.monotonic():
            return lease
        self._leases.pop(key, None)
        return None

    async def acquire(self, key: str, owner: str) -> bool:
        lease = self._live(key)
        if lease and lease[0] != owner:
            return False
        self._leases[key] = (owner, time.monotonic() + self.ttl)
        return True

    async def renew(self, key: str, owner: str) -> bool:
        lease = self._live(key)
        if not lease or lease[0] != owner:
            return False
        self._leases[key] = (owner, time.monotonic() + self.ttl)
        return True

    async def release(self, key: str, owner: str) -> None:
        lease = self._live(key)
        if lease and lease[0] == owner:
            del self._leases[key]

    async def holder(self, key: str) -> str | None:
        lease = self._live(key)
        return lease[0] if lease else None


class MemoryKV:
    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}

    async def put(self, key: str, value: bytes) -> None:
        self._data[key] = value

    async def get(self, key: str) -> bytes | None:
        return self._data.get(key)

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def keys(self) -> list[str]:
        return sorted(self._data)


class MemoryBlobs(MemoryKV):
    pass


def memory_backend(lease_ttl: float = LEASE_TTL_SECONDS, ack_wait: float = 60.0) -> Backend:
    return Backend(bus=MemoryBus(ack_wait=ack_wait), leases=MemoryLeases(lease_ttl), jobs=MemoryKV(), blobs=MemoryBlobs())
