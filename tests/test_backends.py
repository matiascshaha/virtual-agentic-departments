"""The same behavior from the in-memory backend and from NATS JetStream."""

from __future__ import annotations

import asyncio

import pytest

from vdept.backends.memory import memory_backend
from vdept.backends.nats import nats_backend
from vdept.backends.sessions import BlobSessionStore
from vdept.messages.naming import JobKey, Names

NAMES = Names("demo")


@pytest.fixture(params=["memory", "nats"])
async def backend(request):
    if request.param == "memory":
        b = memory_backend(lease_ttl=1.0, ack_wait=1.0)
        yield b
        return
    url = request.getfixturevalue("nats_url")
    b = await nats_backend(url, NAMES, lease_ttl=1.0, ack_wait=1.0)
    yield b
    await b.close()


async def test_pullers_sharing_a_durable_split_the_work(backend):
    subject = NAMES.tasks("developer")
    for i in range(6):
        await backend.bus.publish(subject, f"t{i}".encode())

    async def puller() -> list[bytes]:
        got = []
        while (d := await backend.bus.pull(subject, "role-developer", 0.5)) is not None:
            got.append(d.data)
            await d.ack()
        return got

    a, b = await asyncio.gather(puller(), puller())
    assert sorted(a + b) == [f"t{i}".encode() for i in range(6)]
    assert not set(a) & set(b)


async def test_nak_redelivers_and_counts_attempts(backend):
    subject = NAMES.tasks("qa")
    await backend.bus.publish(subject, b"x")
    first = await backend.bus.pull(subject, "role-qa", 2)
    assert first.num_delivered == 1
    await first.nak(delay=0.2)
    assert await backend.bus.pull(subject, "role-qa", 0.05) is None  # held back by the delay
    second = await backend.bus.pull(subject, "role-qa", 3)
    assert second.data == b"x" and second.num_delivered == 2
    await second.ack()
    assert await backend.bus.pull(subject, "role-qa", 0.3) is None


async def test_unacked_message_comes_back_after_ack_wait(backend):
    subject = NAMES.tasks("reviewer")
    await backend.bus.publish(subject, b"y")
    first = await backend.bus.pull(subject, "role-reviewer", 2)
    assert first is not None  # never acked: a crashed copy
    again = await backend.bus.pull(subject, "role-reviewer", 5)
    assert again is not None and again.data == b"y" and again.num_delivered == 2
    await again.ack()


async def test_fan_out_subscribers_each_see_every_event(backend):
    await backend.bus.publish(NAMES.events, b"e1")
    await backend.bus.publish(NAMES.events, b"e2")

    async def read_two() -> list[bytes]:
        out = []
        async for data in backend.bus.subscribe(NAMES.events, from_start=True):
            out.append(data)
            if len(out) == 2:
                return out
        return out

    a, b = await asyncio.wait_for(asyncio.gather(read_two(), read_two()), 5)
    assert a == b == [b"e1", b"e2"]


async def test_mailbox_per_job(backend):
    job = JobKey("req-1", "payments", "manager")
    other = JobKey("req-1", "search", "manager")
    await backend.bus.publish(NAMES.mailbox(job), b"for-payments")
    await backend.bus.publish(NAMES.mailbox(other), b"for-search")
    d = await backend.bus.pull(NAMES.mailbox(job), NAMES.mailbox_consumer(job), 2)
    assert d.data == b"for-payments"
    await d.ack()
    assert await backend.bus.pull(NAMES.mailbox(job), NAMES.mailbox_consumer(job), 0.3) is None
    await backend.bus.delete_consumer(NAMES.mailbox(job), NAMES.mailbox_consumer(job))


async def test_lease_is_exclusive_renewable_and_expires(backend):
    leases, key = backend.leases, "req-1/payments/manager"
    assert await leases.acquire(key, "copy-a")
    assert await leases.acquire(key, "copy-a")  # re-entrant for the holder
    assert not await leases.acquire(key, "copy-b")
    assert await leases.holder(key) == "copy-a"
    assert await leases.renew(key, "copy-a")
    assert not await leases.renew(key, "copy-b")
    await asyncio.sleep(1.6)  # copy-a dies: no renewal
    assert await leases.holder(key) is None
    assert await leases.acquire(key, "copy-b")
    await leases.release(key, "copy-a")  # not the holder: no effect
    assert await leases.holder(key) == "copy-b"
    await leases.release(key, "copy-b")
    assert await leases.acquire(key, "copy-c")


async def test_job_registry(backend):
    assert await backend.jobs.keys() == []
    await backend.jobs.put("req-1/main/manager", b"{}")
    assert await backend.jobs.get("req-1/main/manager") == b"{}"
    assert await backend.jobs.keys() == ["req-1/main/manager"]
    assert await backend.jobs.get("missing") is None


async def test_session_store_appends_dedupes_and_loads(backend):
    store = BlobSessionStore(backend.blobs)
    key = {"project_key": "anything", "session_id": "abc"}
    assert await store.load(key) is None
    assert not await store.exists("abc")
    await store.append(key, [{"uuid": "1", "type": "user"}, {"type": "title"}])
    await store.append(key, [{"uuid": "1", "type": "user"}, {"uuid": "2", "type": "assistant"}])
    assert await store.load(key) == [{"uuid": "1", "type": "user"}, {"type": "title"}, {"uuid": "2", "type": "assistant"}]
    assert await store.exists("abc")
    sub = {**key, "subpath": "subagents/agent-1"}
    await store.append(sub, [{"uuid": "s"}])
    assert await store.load(sub) == [{"uuid": "s"}]


async def test_reading_while_another_task_overwrites_gets_a_whole_value(backend):
    values = {bytes([i]) * 200_000 for i in range(30)}
    await backend.blobs.put("state", bytes([0]) * 200_000)

    async def overwrite() -> None:
        for value in sorted(values):
            await backend.blobs.put("state", value)

    async def read() -> None:
        while not writing.done():
            assert await backend.blobs.get("state") in values

    writing = asyncio.create_task(overwrite())
    async with asyncio.timeout(20):
        await asyncio.gather(writing, *(read() for _ in range(5)))


async def test_acknowledged_mail_is_gone_after_its_reader_is_deleted(backend):
    """A worker's mailbox reader is deleted after each task, and the next task must get only what is new."""
    job = JobKey("req-1", "main", "worker.api")
    subject, durable = NAMES.mailbox(job), NAMES.mailbox_consumer(job)
    await backend.bus.publish(subject, b"read")
    await backend.bus.publish(subject, b"not acknowledged")
    await (await backend.bus.pull(subject, durable, 2)).ack()
    assert (await backend.bus.pull(subject, durable, 2)).data == b"not acknowledged"
    await backend.bus.delete_consumer(subject, durable)
    assert (await backend.bus.pull(subject, durable, 2)).data == b"not acknowledged"
