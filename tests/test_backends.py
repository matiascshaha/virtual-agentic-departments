"""The same behavior from the in-memory backend and from NATS JetStream."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_backend

from vdept.backends.base import NobodyAnswers
from vdept.messages.naming import Names

NAMES = Names("demo")


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, lock_seconds=1.0, ack_wait=1.0)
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
    subject = NAMES.tasks("tester")
    await backend.bus.publish(subject, b"y")
    first = await backend.bus.pull(subject, "role-tester", 2)
    assert first is not None  # never acked: a crashed copy
    again = await backend.bus.pull(subject, "role-tester", 5)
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


async def test_mailbox_per_agent(backend):
    job, other = "manager-1", "manager-2"
    await backend.bus.publish(NAMES.mailbox(job), b"for-payments")
    await backend.bus.publish(NAMES.mailbox(other), b"for-search")
    d = await backend.bus.pull(NAMES.mailbox(job), NAMES.mailbox_consumer(job), 2)
    assert d.data == b"for-payments"
    await d.ack()
    assert await backend.bus.pull(NAMES.mailbox(job), NAMES.mailbox_consumer(job), 0.3) is None
    await backend.bus.delete_consumer(NAMES.mailbox(job), NAMES.mailbox_consumer(job))


async def test_acknowledged_mail_is_gone_after_its_reader_is_deleted(backend):
    """A worker's mailbox reader is deleted after each task, and the next task must get only what is new."""
    job = "worker-1"
    subject, durable = NAMES.mailbox(job), NAMES.mailbox_consumer(job)
    await backend.bus.publish(subject, b"read")
    await backend.bus.publish(subject, b"not acknowledged")
    await (await backend.bus.pull(subject, durable, 2)).ack()
    assert (await backend.bus.pull(subject, durable, 2)).data == b"not acknowledged"
    await backend.bus.delete_consumer(subject, durable)
    assert (await backend.bus.pull(subject, durable, 2)).data == b"not acknowledged"


async def test_a_question_gets_one_answer_from_whoever_serves_it(backend):
    subject, served = NAMES.listening("manager"), []
    with pytest.raises(NobodyAnswers):
        await backend.bus.ask(subject, b"hello", timeout=0.5)

    async def answer(data: bytes) -> bytes:
        served.append(data)
        return data.upper()

    tasks = [asyncio.create_task(backend.bus.serve(subject, answer)) for _ in range(2)]
    await asyncio.sleep(0.2)
    assert [await backend.bus.ask(subject, text, timeout=5) for text in (b"a", b"b", b"c")] == [b"A", b"B", b"C"]
    assert served == [b"a", b"b", b"c"]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    with pytest.raises(NobodyAnswers):
        await backend.bus.ask(subject, b"hello", timeout=0.5)
