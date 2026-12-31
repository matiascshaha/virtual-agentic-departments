"""A manager that scales to zero: no copy runs unless a queue the chart gives KEDA has a message."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from conftest import make_backend, make_runtime
from test_flow import TIMEOUT, collect_until_final, events, running

from vdept.channels.terminal import is_final, outbox, send_reply, send_request
from vdept.deploy.chart import queues
from vdept.messages.envelope import Envelope
from vdept.messages.naming import Names
from vdept.records.base import Agent, Task
from vdept.runtime import sending
from vdept.runtime.heartbeat import heartbeat
from vdept.runtime.manager import ManagerRunner
from vdept.runtime.sending import send_to_agent

NAMES = Names("demo")
MANAGERS = ["manager"]
BOSS = "manager-1"
MAILBOX = NAMES.mailbox(BOSS)
NOTICES = NAMES.mail_notices("manager")


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, ack_wait=1.0)
    yield b
    await b.close()


async def waiting(backend, queue) -> int:
    """What KEDA's nats-jetstream scaler reads: messages not delivered yet, plus those not acknowledged."""
    if not hasattr(backend.bus, "js"):
        return int(await backend.bus.has_messages(queue.subject))
    info = await backend.bus.js.consumer_info(queue.stream, queue.consumer)
    return info.num_pending + info.num_ack_pending


class Autoscaler:
    """KEDA with no cooldown: one manager copy while a watched queue has messages, else none."""

    def __init__(self, department, backend, script):
        self.department, self.backend, self.script = department, backend, script
        self.queues = queues(NAMES, "manager", "manager")
        self.copies = 0
        self.at_zero = asyncio.Event()

    async def run(self) -> None:
        for queue in self.queues:
            await self.backend.bus.ensure_consumer(queue.subject, queue.consumer)
        async with contextlib.AsyncExitStack() as copy:
            while True:
                has_work = any([await waiting(self.backend, queue) for queue in self.queues])
                if has_work and (self.copies == 0 or self.at_zero.is_set()):
                    self.copies += 1
                    self.at_zero.clear()
                    rt, _ = make_runtime(self.department, {"manager": self.script}, backend=self.backend, copy_id=f"copy-{self.copies}")
                    await copy.enter_async_context(running(rt, ["manager"]))
                elif not has_work and self.copies:
                    await copy.aclose()
                    self.at_zero.set()
                await asyncio.sleep(0.05)


async def test_manager_stopped_between_messages_wakes_for_each_one(department, backend):
    turns: list[tuple[str, bool]] = []

    async def manager(request, call):
        p = request.prompt
        await request.session.append({"session_id": request.session_id}, [{"type": "user"}])
        if "A person sent a new request" in p:
            turns.append(("request", request.resume))
            await call("update_plan", markdown="## Success criteria\n\n- [x] review: written by the first copy\n")
            await call("assign_task", role="worker", task="Build it", worker="good")
        elif "reports done" in p:
            turns.append(("result", request.resume))
            await call("assign_task", role="worker", task="Break it", worker="bad")
        elif "reports blocked" in p:
            turns.append(("failure", request.resume))
            await call("message_human", text="Ship it?", expects_reply=True)
        elif len(turns) == 3:
            turns.append(("answer, failed", request.resume))
            raise RuntimeError("overloaded")
        else:
            turns.append(("answer", request.resume))
            await call("finish", status="done", summary="shipped")
        return "ok"

    async def worker(request, call):
        await scaler.at_zero.wait()
        if "Break it" in request.prompt:
            raise RuntimeError("broken")
        return await call("finish_task", status="done", summary="built")

    scaler = Autoscaler(department, backend, manager)
    rt, _ = make_runtime(department, {"worker": worker}, backend=backend)

    async def answer_when_asked(request_id: str) -> None:
        async for env in outbox(backend.bus, NAMES, request_id, from_start=True):
            if env.type == "human.question":
                await scaler.at_zero.wait()
                await send_reply(backend, NAMES, MANAGERS, env.reply_to, "Yes")
                return

    request_id = await send_request(backend, NAMES, "manager", "Build it")
    scaling = asyncio.create_task(scaler.run())
    try:
        async with running(rt, ["worker"]), asyncio.timeout(TIMEOUT):
            await answer_when_asked(request_id)
            seen = await collect_until_final(rt, request_id)
            await scaler.at_zero.wait()
    finally:
        scaling.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await scaling

    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "shipped"
    assert turns == [("request", False), ("result", True), ("failure", True), ("answer, failed", True), ("answer", True)]
    assert scaler.copies >= 4, "a new copy for the request, the result, the failure and the answer"


def message() -> Envelope:
    return Envelope(type="task.done", request_id="r1", from_="worker", to="manager", payload={"summary": "yes"})


async def add_manager(backend, agent_id: str = BOSS, request_id: str = "r1") -> None:
    """A manager at work, whose own task was read before."""
    manager = Agent(id=agent_id, request_id=request_id, role="manager", branch=f"{request_id}/main")
    task = Task(manager.id, "Build it")
    await backend.records.create_request("Build it", manager, task)
    await backend.records.mark_sent(task.id)


async def send(backend, agent_id: str = BOSS) -> None:
    await send_to_agent(backend, NAMES, MANAGERS, agent_id, message())


@pytest.fixture
def published(backend, monkeypatch) -> list[str]:
    """The subject of every message published, in order."""
    subjects: list[str] = []
    publish = backend.bus.publish

    async def record(subject: str, data: bytes) -> None:
        await publish(subject, data)
        subjects.append(subject)

    monkeypatch.setattr(backend.bus, "publish", record)
    return subjects


async def wait_until(condition) -> None:
    async with asyncio.timeout(TIMEOUT):
        while True:
            if await condition():
                return
            await asyncio.sleep(0.05)


async def test_mail_is_stored_before_its_notice(backend, published):
    await add_manager(backend)
    await send(backend)
    assert published == [MAILBOX, NOTICES]


async def test_only_a_manager_at_work_gets_a_notice(backend, published):
    await add_manager(backend)
    lock = await backend.records.take(BOSS, "a")
    worker = Agent(id="worker-1", request_id="r1", role="worker", branch="r1/main", manager_id=BOSS)
    await backend.records.start(lock, worker, Task(worker.id, "x"))
    await backend.records.close(lock)
    for agent_id in (BOSS, "worker-1", "nobody"):
        await send(backend, agent_id)
    assert published == [NAMES.mailbox(agent_id) for agent_id in (BOSS, "worker-1", "nobody")]


@pytest.mark.parametrize("broken", ["lookup", "notice"])
async def test_a_failed_notice_is_tried_again_without_storing_the_mail_twice(backend, published, monkeypatch, broken):
    await add_manager(backend)
    monkeypatch.setattr(sending, "NOTICE_RETRY_DELAYS", (0.01, 0.01))
    target, name = (backend.records, "get_agent") if broken == "lookup" else (backend.bus, "publish")
    real, failures = getattr(target, name), []

    async def flaky(key: str, *args):
        if key != MAILBOX and len(failures) < 2:
            failures.append(key)
            raise TimeoutError("nats: timeout")
        return await real(key, *args)

    monkeypatch.setattr(target, name, flaky)
    await send(backend)
    assert len(failures) == 2 and published == [MAILBOX, NOTICES]


async def test_a_notice_alone_makes_a_copy_take_the_manager(department, backend):
    await add_manager(backend)
    handled = asyncio.Event()

    async def manager(request, call):
        handled.set()
        return "ok"

    await send(backend)
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    runner = ManagerRunner(rt, rt.agents["manager"])
    delivery = await backend.bus.pull(NOTICES, NAMES.mail_notices_consumer("manager"), 2)
    await runner.take_mail(delivery, BOSS)
    await asyncio.wait_for(handled.wait(), TIMEOUT)
    [job] = runner.active.values()
    job.cancel()
    await asyncio.wait({job}, timeout=TIMEOUT)
    assert job.cancelled()


async def test_two_notices_at_once_start_a_manager_once(department, backend, monkeypatch):
    await add_manager(backend)
    await send(backend)
    await send(backend)
    take = backend.records.take

    async def slow_take(agent_id: str, machine: str):
        await asyncio.sleep(0.2)
        return await take(agent_id, machine)

    async def manager(request, call):
        return "ok"

    monkeypatch.setattr(backend.records, "take", slow_take)
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]):
        await wait_until(lambda: has_turn(rt))
    assert [e.type for e in await events(rt)].count("started") == 1


async def test_a_stop_gets_through_while_a_heartbeat_ends(department):
    rt, _ = make_runtime(department, {})

    async def turn():
        async with heartbeat(rt, None, None):
            asyncio.get_running_loop().call_soon(task.cancel)
        await asyncio.Event().wait()

    task = asyncio.create_task(turn())
    await asyncio.wait({task}, timeout=2)
    assert task.cancelled()


async def test_waking_up_leaves_managers_without_mail_alone(department, backend):
    await add_manager(backend)
    await add_manager(backend, "manager-idle", "r2")

    async def manager(request, call):
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    await send(backend)
    async with running(rt, ["manager"]):
        await wait_until(lambda: has_turn(rt))
        await asyncio.sleep(3 * rt.renew_every)
    assert {e.job for e in await events(rt) if e.type == "started"} == {BOSS}


async def has_turn(rt) -> bool:
    return any(e.type == "turn" for e in await events(rt))


async def test_a_manager_that_cannot_start_is_reported_once_and_finishes_when_it_can(department, remotes, backend):
    await add_manager(backend)
    await send(backend)
    handled: list[str] = []

    async def manager(request, call):
        handled.append(request.prompt)
        return await call("assign_task", role="worker", task="Go on", files=[])

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    (remotes / "backend.git").rename(remotes / "gone.git")

    async def failed_often() -> bool:
        return (await rt.records.get_agent(BOSS)).failed_starts >= 7

    async with running(rt, ["manager"]):
        await wait_until(failed_often)
        assert await backend.bus.has_messages(NOTICES), "the manager stays awake while it goes on trying"
        assert not handled
        (remotes / "gone.git").rename(remotes / "backend.git")
        await wait_until(lambda: has_turn(rt))

    assert len(handled) == 1 and (await rt.records.get_agent(BOSS)).failed_starts == 0
    assert [e.type for e in await events(rt) if e.type == "failed"] == ["failed"]
    stream = outbox(backend.bus, NAMES, "r1", from_start=True)
    blocked = await asyncio.wait_for(anext(stream), TIMEOUT)
    assert blocked.type == "task.blocked" and "cloning backend" in blocked.payload["summary"]
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(stream), 0.5)


async def test_one_failed_renewal_does_not_lose_the_lock(department):
    rt, _ = make_runtime(department, {}, renew_every=0.01)
    calls = []

    async def renew() -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError
        return True

    async with heartbeat(rt, None, renew) as lost:
        await asyncio.sleep(0.1)
    assert len(calls) > 2 and not lost.is_set()
