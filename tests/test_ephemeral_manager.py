"""A manager that scales to zero: no copy runs unless a queue the chart gives KEDA has a message."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from conftest import make_runtime
from test_flow import TIMEOUT, collect_until_final, running

from vdept.backends.memory import memory_backend
from vdept.backends.nats import nats_backend
from vdept.channels.terminal import is_final, outbox, send_answer, send_request
from vdept.deploy.chart import queues
from vdept.messages.naming import Names

NAMES = Names("demo")


@pytest.fixture(params=["memory", "nats"])
async def backend(request):
    if request.param == "memory":
        yield memory_backend(ack_wait=1.0)
        return
    b = await nats_backend(request.getfixturevalue("nats_url"), NAMES, ack_wait=1.0)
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
        self.queues = queues(NAMES, "manager", True)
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
        await rt.sessions.append({"session_id": request.session_id}, [{"type": "user"}])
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
                await send_answer(backend, NAMES, env.reply_to, "Yes")
                return

    request_id = await send_request(backend.bus, NAMES, "manager", "Build it")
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
