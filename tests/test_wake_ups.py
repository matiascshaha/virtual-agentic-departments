"""A manager that stops with its scope open and nothing on its way is woken, a few times in a row (R65)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_backend, make_runtime
from test_agent_ids import is_new
from test_backlog import finish
from test_flow import running
from test_follow_up import reports
from test_pull_requests import a_worker, department_of, until

from vdept.channels.terminal import outbox, send_reply, send_request
from vdept.runtime.wake_ups import MOST_WAKE_UPS

WOKEN = "VD wakes you"
UNMET = "## Success criteria\n\n- [ ] run backend: test -f a.txt\n"


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, lock_seconds=2.0, ack_wait=3.0)
    yield b
    await b.close()


async def blocked_reports(rt, request_id: str) -> list[str]:
    found, stream = [], outbox(rt.backend.bus, rt.names, request_id, from_start=True)
    try:
        while True:
            env = await asyncio.wait_for(anext(stream), 0.5)
            found += [env.payload["summary"]] if env.type == "task.blocked" else []
    except TimeoutError:
        return found


def woken(turns: list[str]) -> int:
    return sum(WOKEN in turn for turn in turns)


async def test_a_manager_that_forgot_the_next_step_goes_on(department, backend):
    turns = []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it", files=[])
        return await finish(call) if WOKEN in request.prompt else "I have read the report"

    async def worker(request, call):
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        assert await reports(rt, request_id, 1) == ["ok"]
    assert len(turns) == 3 and "This is time 1 of 3 in a row" in turns[2]


async def test_after_a_few_times_the_person_hears_what_is_missing_and_can_send_it_on(department, backend):
    turns = []

    async def manager(request, call):
        turns.append(request.prompt)
        if "Go on" in request.prompt:
            return await finish(call)
        return await call("update_plan", markdown=UNMET) if is_new(request) else "hm"

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    async with running(rt, ["manager"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: blocked_reports(rt, request_id))
        await asyncio.sleep(1)
        [report] = await blocked_reports(rt, request_id)
        assert "found no next step" in report and "[FAIL] run backend: test -f a.txt" in report
        assert woken(turns) == MOST_WAKE_UPS and len(turns) == MOST_WAKE_UPS + 1
        await send_reply(rt.backend, rt.names, rt.registry.managers(), request_id, "Go on")
        assert await reports(rt, request_id, 1) == ["ok"]


async def test_another_message_in_between_starts_the_count_again(department, backend):
    turns = []

    async def manager(request, call):
        turns.append(request.prompt)
        if woken(turns) == MOST_WAKE_UPS and WOKEN in request.prompt:
            return await call("assign_task", role="worker", task="Build it", files=[])
        return await finish(call) if woken(turns) > MOST_WAKE_UPS else "hm"

    async def worker(request, call):
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        assert await reports(rt, request_id, 1) == ["ok"]
    assert "This is time 1 of 3" in turns[-1]


@pytest.mark.parametrize("waits_for", ["worker", "answer", "blocked", "told", "worker's question"])
async def test_a_manager_that_waits_for_something_is_left_alone(department, backend, waits_for):
    turns, end = [], asyncio.Event()

    async def manager(request, call):
        turns.append(request.prompt)
        if not is_new(request):
            return "noted"
        if waits_for in ("worker", "worker's question"):
            return await call("assign_task", role="worker", task="Build it", files=[])
        if waits_for == "blocked":
            return await call("finish", status="blocked", summary="Which one?")
        return await call("message_human", text="Which one?", expects_reply=waits_for == "answer")

    async def worker(request, call):
        if waits_for == "worker":
            await end.wait()
        await call("message_human", text="Which table?", expects_reply=True)
        return await call("finish_task", status="blocked", summary="I asked")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: len(turns) == (2 if waits_for == "worker's question" else 1))
        await asyncio.sleep(1)
        assert woken(turns) == 0
        end.set()


async def test_a_late_report_does_not_make_a_blocked_manager_ask_again(department, backend):
    turns, go = [], asyncio.Event()

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            await call("assign_task", role="worker", task="Build it", files=[])
            return await call("finish", status="blocked", summary="Which one?")
        return await finish(call) if "The red one" in request.prompt else "noted"

    async def worker(request, call):
        await go.wait()
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: blocked_reports(rt, request_id))
        go.set()
        await until(lambda: len(turns) == 2)
        await asyncio.sleep(1)
        assert woken(turns) == 0 and await blocked_reports(rt, request_id) == ["Which one?"]
        assert (await rt.records.first_manager(request_id)).status == "blocked"
        await send_reply(rt.backend, rt.names, rt.registry.managers(), request_id, "The red one")
        assert await reports(rt, request_id, 1) == ["ok"]


async def test_a_manager_below_that_is_blocked_does_not_count_as_work(department, backend):
    turns = []

    async def manager(request, call):
        if "gave you the scope" in request.prompt:
            return await call("finish", status="blocked", summary="Which one?")
        if "Message from" in request.prompt:
            return await finish(call, "the scope is done")
        turns.append(request.prompt)
        if is_new(request):
            return await call("delegate_scope", name="payments", task="Build it")
        if WOKEN in request.prompt:
            below = (await rt.records.overview()).members[1].agent.id
            return await call("send_message", to=below, text="The first")
        return await finish(call) if "reports done" in request.prompt else "noted"

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    async with running(rt, ["manager"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        assert await reports(rt, request_id, 1) == ["ok"]
    assert woken(turns) == 1, "after its answer, the scope below is at work again"


async def test_a_pull_request_that_waits_to_be_merged_lets_the_manager_sleep(department, remotes, on_github, backend):
    turns = []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a", files=["backend/a.txt"])
        return await finish(call) if "was merged" in request.prompt else "It waits for the person"

    rt = department_of(department, manager, a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: len(turns) == 2)
        await asyncio.sleep(1)
        assert woken(turns) == 0
        on_github.merge(pull["number"])
        assert await reports(rt, request_id, 1) == ["ok"]


async def test_news_that_is_saved_but_not_sent_yet_wakes_the_manager(department, remotes, on_github, backend, monkeypatch):
    turns, update_pull = [], backend.records.update_pull

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a", files=["backend/a.txt"])
        if len(turns) == 2:
            [pull] = on_github.pulls.values()
            on_github.close(pull["number"])
            await until(lambda: backend.records.messages([request_id]))
            return "It waits for the person"
        return await finish(call)

    async def save_long_before_it_is_sent(*args):
        saved = await update_pull(*args)
        await asyncio.sleep(1 if saved else 0)
        return saved

    monkeypatch.setattr(backend.records, "update_pull", save_long_before_it_is_sent)
    rt = department_of(department, manager, a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        assert await reports(rt, request_id, 1) == ["ok"]
    assert len(turns) == 3 and "was closed without being merged" in turns[2], turns[2]
