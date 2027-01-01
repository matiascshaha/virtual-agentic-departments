"""NATS JetStream backend: streams for tasks and mailboxes. The records and sessions are in Postgres (R48)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from urllib.parse import urlparse

import nats
from nats.errors import Error as NatsError
from nats.errors import NoRespondersError
from nats.errors import TimeoutError as NatsTimeoutError
from nats.js import JetStreamContext
from nats.js.api import (
    AckPolicy,
    ConsumerConfig,
    DeliverPolicy,
    RetentionPolicy,
    StreamConfig,
)
from nats.js.errors import BadRequestError, NotFoundError

from ..messages.naming import Names
from ..passwords import without_password
from ..records.base import Records
from .base import Backend, NobodyAnswers

ACK_WAIT_SECONDS = 60.0
CONNECT_SECONDS = 15.0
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

    async def ask(self, subject: str, data: bytes, timeout: float) -> bytes:
        try:
            return (await self.nc.request(subject, data, timeout=timeout)).data
        except (NoRespondersError, NatsTimeoutError, TimeoutError) as e:
            raise NobodyAnswers(subject) from e

    async def serve(self, subject: str, answer: Callable[[bytes], Awaitable[bytes]]) -> None:
        sub = await self.nc.subscribe(subject, queue="answers")
        try:
            async for message in sub.messages:
                await message.respond(await answer(message.data))
        finally:
            await sub.unsubscribe()

    async def close(self) -> None:
        # Pull subscriptions first: a drain waits on every open subscription.
        for sub in self._subs.values():
            with contextlib.suppress(Exception):
                await sub.unsubscribe()
        self._subs.clear()
        await self.nc.drain()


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


async def nats_backend(url: str, names: Names, records: Records, ack_wait: float = ACK_WAIT_SECONDS) -> Backend:
    """Connect, create every stream (the one-time setup step), and return the backend."""
    if not await _reachable(url):
        raise BackendUnavailable(
            f"Cannot reach NATS at {without_password(url)}. Start one with `vd dev-server`, or pass --nats / set VD_NATS."
        )
    # Once connected, keep reconnecting for as long as it takes: runners are long-lived.
    connecting = nats.connect(url, name=f"vdept-{names.project}", drain_timeout=5, max_reconnect_attempts=-1, error_cb=_log_error)
    try:
        nc = await asyncio.wait_for(connecting, CONNECT_SECONDS)  # with a wrong password it would try forever
    except TimeoutError as e:
        raise BackendUnavailable(f"NATS at {without_password(url)} does not let VD in. Check the user and the password in VD_NATS.") from e
    js = nc.jetstream()
    bus = NatsBus(nc, js, names, ack_wait=ack_wait)
    await bus.setup()
    return Backend(bus=bus, records=records)


async def answer_forever(url: str, subject: str, answer: Callable[[bytes], Awaitable[bytes]]) -> None:
    """Serve ``Bus.ask`` on ``subject``, one question at a time. NATS may start later than this, and may go away for a while."""
    while True:
        try:
            nc = await nats.connect(url, name=subject, allow_reconnect=True, max_reconnect_attempts=-1, error_cb=_log_error)
        except (OSError, NatsError):
            await asyncio.sleep(5)
            continue
        try:
            async for message in (await nc.subscribe(subject)).messages:
                await message.respond(await answer(message.data))
        except NatsError as e:
            await _log_error(e)
        finally:
            await nc.close()
