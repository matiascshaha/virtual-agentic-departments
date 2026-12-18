"""NATS JetStream backend: streams for tasks and mailboxes, KV with expiry for scope
leases, KV for the job registry, and the object store for sessions (one dependency).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import nats
from nats.errors import TimeoutError as NatsTimeoutError
from nats.js import JetStreamContext
from nats.js.api import (
    AckPolicy,
    ConsumerConfig,
    DeliverPolicy,
    KeyValueConfig,
    RetentionPolicy,
    StreamConfig,
)
from nats.js.errors import (
    BadRequestError,
    DigestMismatchError,
    KeyNotFoundError,
    KeyWrongLastSequenceError,
    NotFoundError,
    ObjectNotFoundError,
)

from ..messages.naming import Names
from .base import LEASE_TTL_SECONDS, Backend

ACK_WAIT_SECONDS = 60.0
OVERWRITE_CHECK_SECONDS = 1.0
log = logging.getLogger("vdept")
DAY = 24 * 3600


class _NatsDelivery:
    def __init__(self, msg):
        self._msg = msg
        self.data = msg.data
        self.num_delivered = msg.metadata.num_delivered

    async def ack(self) -> None:
        await self._msg.ack()

    async def nak(self, delay: float = 0.0) -> None:
        await self._msg.nak(delay=delay or None)

    async def in_progress(self) -> None:
        await self._msg.in_progress()


class NatsBus:
    def __init__(self, nc, js: JetStreamContext, names: Names, ack_wait: float = ACK_WAIT_SECONDS):
        self.nc, self.js, self.names, self.ack_wait = nc, js, names, ack_wait
        self._subs: dict[str, object] = {}

    def _streams(self) -> list[StreamConfig]:
        n = self.names
        return [
            StreamConfig(
                name=n.work_stream,
                subjects=[f"{n.prefix}.agent.*.tasks", f"{n.prefix}.requests.*"],
                retention=RetentionPolicy.WORK_QUEUE,
            ),
            StreamConfig(name=n.mail_stream, subjects=[f"{n.prefix}.job.>"], retention=RetentionPolicy.WORK_QUEUE),
            StreamConfig(name=n.humans_stream, subjects=[n.humans_outbox], max_age=30 * DAY),
            StreamConfig(name=n.events_stream, subjects=[n.events], max_age=7 * DAY),
        ]

    async def setup(self) -> None:
        for config in self._streams():
            try:
                await self.js.add_stream(config)
            except BadRequestError:
                await self.js.update_stream(config)

    def _stream_for(self, subject: str) -> str:
        n = self.names
        if subject.startswith(f"{n.prefix}.job."):
            return n.mail_stream
        if subject == n.humans_outbox:
            return n.humans_stream
        if subject == n.events:
            return n.events_stream
        return n.work_stream

    async def publish(self, subject: str, data: bytes) -> None:
        await self.js.publish(subject, data)

    def _consumer_config(self, subject: str, durable: str) -> ConsumerConfig:
        return ConsumerConfig(
            durable_name=durable,
            ack_policy=AckPolicy.EXPLICIT,
            ack_wait=self.ack_wait,
            max_deliver=-1,
            filter_subject=subject,
        )

    async def ensure_consumer(self, subject: str, durable: str) -> None:
        """Create a role's pull consumer ahead of its first copy, so an autoscaler can watch its queue (R18)."""
        await self.js.add_consumer(self._stream_for(subject), self._consumer_config(subject, durable))

    async def pull(self, subject: str, durable: str, timeout: float) -> _NatsDelivery | None:
        sub = self._subs.get(durable)
        if sub is None:
            config = self._consumer_config(subject, durable)
            sub = await self.js.pull_subscribe(subject, durable=durable, stream=self._stream_for(subject), config=config)
            self._subs[durable] = sub
        try:
            msgs = await sub.fetch(1, timeout=timeout)
        except (NatsTimeoutError, TimeoutError):
            return None
        return _NatsDelivery(msgs[0]) if msgs else None

    async def subscribe(self, subject: str, from_start: bool = False) -> AsyncIterator[bytes]:
        policy = DeliverPolicy.ALL if from_start else DeliverPolicy.NEW
        sub = await self.js.subscribe(
            subject,
            stream=self._stream_for(subject),
            ordered_consumer=True,
            deliver_policy=policy,
        )
        try:
            async for msg in sub.messages:
                yield msg.data
        finally:
            await sub.unsubscribe()

    async def has_messages(self, subject: str) -> bool:
        info = await self.js.stream_info(self._stream_for(subject), subjects_filter=subject)
        return bool(info.state.subjects)

    async def delete_consumer(self, subject: str, durable: str) -> None:
        sub = self._subs.pop(durable, None)
        if sub is not None:
            await sub.unsubscribe()
        try:
            await self.js.delete_consumer(self._stream_for(subject), durable)
        except NotFoundError:
            pass

    async def close(self) -> None:
        # Pull subscriptions first: a drain waits on every open subscription.
        for sub in self._subs.values():
            with contextlib.suppress(Exception):
                await sub.unsubscribe()
        self._subs.clear()
        await self.nc.drain()


class NatsLeases:
    """Scope leases on a KV bucket whose entries expire after the lease TTL."""

    def __init__(self, kv):
        self.kv = kv

    async def _get(self, key: str):
        try:
            return await self.kv.get(key)
        except KeyNotFoundError:
            return None

    async def acquire(self, key: str, owner: str) -> bool:
        try:
            await self.kv.create(key, owner.encode())
            return True
        except KeyWrongLastSequenceError:
            entry = await self._get(key)
            if entry is None or entry.value is None:
                return await self._create_quiet(key, owner)
            if entry.value.decode() == owner:
                return await self._update_quiet(key, owner, entry.revision)
            return False

    async def _create_quiet(self, key: str, owner: str) -> bool:
        try:
            await self.kv.create(key, owner.encode())
            return True
        except KeyWrongLastSequenceError:
            return False

    async def _update_quiet(self, key: str, owner: str, revision: int) -> bool:
        try:
            await self.kv.update(key, owner.encode(), last=revision)
            return True
        except KeyWrongLastSequenceError:
            return False

    async def renew(self, key: str, owner: str) -> bool:
        entry = await self._get(key)
        if entry is None or entry.value is None or entry.value.decode() != owner:
            return False
        return await self._update_quiet(key, owner, entry.revision)

    async def release(self, key: str, owner: str) -> None:
        entry = await self._get(key)
        if entry is not None and entry.value is not None and entry.value.decode() == owner:
            try:
                await self.kv.delete(key, last=entry.revision)
            except KeyWrongLastSequenceError:
                pass

    async def holder(self, key: str) -> str | None:
        entry = await self._get(key)
        return entry.value.decode() if entry is not None and entry.value else None


class NatsKV:
    def __init__(self, kv):
        self.kv = kv

    async def put(self, key: str, value: bytes) -> None:
        await self.kv.put(key, value)

    async def get(self, key: str) -> bytes | None:
        try:
            entry = await self.kv.get(key)
        except KeyNotFoundError:
            return None
        return entry.value

    async def delete(self, key: str) -> None:
        await self.kv.delete(key)

    async def keys(self) -> list[str]:
        try:
            return sorted(await self.kv.keys())
        except Exception as e:  # nats-py raises NoKeysError for an empty bucket
            if type(e).__name__ == "NoKeysError":
                return []
            raise


class NatsBlobs:
    def __init__(self, obs):
        self.obs = obs

    async def put(self, name: str, data: bytes) -> None:
        await self.obs.put(name, data)

    async def get(self, name: str) -> bytes | None:
        """Overwriting a value deletes its old data, and a read of that data would wait forever. So read again when that happens."""
        try:
            while True:
                version = (await self.obs.get_info(name)).nuid
                reading = asyncio.create_task(self.obs.get(name))
                try:
                    while not (await asyncio.wait({reading}, timeout=OVERWRITE_CHECK_SECONDS))[0]:
                        if (await self.obs.get_info(name)).nuid != version:
                            break
                    else:
                        return reading.result().data
                except DigestMismatchError:
                    if (await self.obs.get_info(name)).nuid == version:
                        raise
                finally:
                    reading.cancel()
        except (ObjectNotFoundError, NotFoundError):
            return None


class BackendUnavailable(Exception):
    """The NATS server cannot be reached."""


async def _reachable(url: str, timeout: float = 3.0) -> bool:
    """One quick TCP check, so a missing server fails in seconds instead of minutes of retries."""
    for server in url.split(","):
        parsed = urlparse(server.strip() if "://" in server else f"nats://{server.strip()}")
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(parsed.hostname or "localhost", parsed.port or 4222), timeout)
        except (OSError, TimeoutError):
            continue
        writer.close()
        return True
    return False


async def _log_error(e: Exception) -> None:
    log.warning("nats: %s", e or type(e).__name__)


async def nats_backend(url: str, names: Names, lease_ttl: float = LEASE_TTL_SECONDS, ack_wait: float = ACK_WAIT_SECONDS) -> Backend:
    """Connect, create every stream and bucket (the one-time setup step), and return the backend."""
    if not await _reachable(url):
        raise BackendUnavailable(f"Cannot reach NATS at {url}. Start one with `vd dev-server`, or pass --nats / set VD_NATS.")
    # Once connected, keep reconnecting for as long as it takes: runners are long-lived.
    nc = await nats.connect(url, name=f"vdept-{names.project}", drain_timeout=5, max_reconnect_attempts=-1, error_cb=_log_error)
    js = nc.jetstream()
    bus = NatsBus(nc, js, names, ack_wait=ack_wait)
    await bus.setup()
    leases = await js.create_key_value(KeyValueConfig(bucket=names.lease_bucket, ttl=lease_ttl))
    jobs = await js.create_key_value(KeyValueConfig(bucket=names.jobs_bucket))
    sessions = await js.create_object_store(names.session_bucket)
    return Backend(bus=bus, leases=NatsLeases(leases), jobs=NatsKV(jobs), blobs=NatsBlobs(sessions))
