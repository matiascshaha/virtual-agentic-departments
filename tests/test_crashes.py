"""Whatever crashes, the work goes on, and nothing is done twice that was already saved (docs/database.md, section 3)."""

from __future__ import annotations

import asyncio
import contextlib

import asyncpg
import pytest
from conftest import add_agent, make_backend, make_runtime
from test_agent_ids import edit_project, is_new
from test_flow import TIMEOUT, collect_until_final, events, running, wait_closed
from test_worker_mail import manager_of, run_request

from vdept.channels.terminal import outbox, send_request
from vdept.messages.envelope import Envelope


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, lease_ttl=1.0, ack_wait=1.5)
    yield b
    await b.close()


def fail_once(monkeypatch, rt, name: str) -> list[str]:
    """The first call fails, as if the copy had died right there."""
    real, calls = getattr(rt, name), []

    async def flaky(*args):
        calls.append(name)
        if len(calls) == 1:
            raise ConnectionError("the copy died here")
        return await real(*args)

    monkeypatch.setattr(rt, name, flaky)
    return calls


async def test_a_saved_result_reaches_the_manager_without_doing_the_work_again(department, backend, monkeypatch):
    runs = []

    async def worker(request, call):
        runs.append(1)
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager_of("Build it"), "worker": worker}, backend=backend)
    told = fail_once(monkeypatch, rt, "report_back")
    assert "worker reports done" in await run_request(rt)
    assert len(runs) == 1 and len(told) >= 3  # the failed one, the worker's again, and the manager's own


async def test_a_manager_that_died_before_telling_the_person_tells_them_without_another_turn(department, backend, monkeypatch):
    turns = []

    async def manager(request, call):
        turns.append(1)
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        await call("finish", status="done", summary="all done")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    fail_once(monkeypatch, rt, "report_back")
    async with running(rt, ["manager"]):
        request_id = await send_request(backend, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, request_id), TIMEOUT)
        await wait_closed(rt, seen[-1].reply_to)
    assert await backend.records.request_status(request_id) == "done"
    assert seen[-1].payload["summary"] == "all done" and len(turns) == 1


async def test_a_copy_that_comes_back_after_losing_its_lock_reports_nothing(department, backend):
    """Copy A stalls past its lock, copy B does the task, then A finishes too. Only B's result counts."""
    stalled, carry_on = asyncio.Event(), asyncio.Event()

    async def slow(request, call):
        stalled.set()
        await carry_on.wait()
        return await call("finish_task", status="done", summary="from the copy that was gone")

    async def quick(request, call):
        return await call("finish_task", status="done", summary="from the new copy")

    reports, heard = [], asyncio.Event()

    async def manager(request, call):
        if is_new(request):
            await call("assign_task", role="worker", task="Build it")
            return "assigned"
        reports.append(request.prompt)
        heard.set()
        return "noted"

    a, _ = make_runtime(department, {"worker": slow}, backend=backend, renew_every=60.0, copy_id="copy-aaaaaa")
    b, _ = make_runtime(department, {"manager": manager, "worker": quick}, backend=backend, copy_id="copy-bbbbbb")
    async with running(a, ["worker"]):
        async with running(b, ["manager"]):
            await send_request(backend, b.names, "manager", "x")
            await asyncio.wait_for(stalled.wait(), TIMEOUT)
            async with running(b, ["worker"]):
                await asyncio.wait_for(heard.wait(), TIMEOUT)
                carry_on.set()
                await asyncio.sleep(1)
    assert len(reports) == 1 and "from the new copy" in reports[0]
    assert [(e.type, e.copy_id) for e in await events(b) if e.agent == "worker" and e.type == "done"] == [("done", "copy-bbbbbb")]


async def test_a_task_or_request_that_is_sent_twice_is_done_once(department, backend):
    turns, runs, heard = [], [], asyncio.Event()

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            await call("assign_task", role="worker", task="Build it")
            [member] = await backend.records.team(request_message.agent_id)
            await rt.send_task(member.task)
            return "assigned"
        heard.set()
        return "noted"

    async def worker(request, call):
        runs.append(1)
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    request_id = await send_request(backend, rt.names, "manager", "x")
    queue = await backend.bus.pull(rt.names.requests("manager"), rt.names.requests_consumer("manager"), 2)
    request_message = Envelope.from_bytes(queue.data)
    await queue.nak()
    await rt.send_task(await backend.records.get_task(request_message.task_id))
    async with running(rt):
        await asyncio.wait_for(heard.wait(), TIMEOUT)
        await asyncio.sleep(2)
    assert request_id == request_message.request_id
    assert len(runs) == 1
    assert sum("A person sent a new request" in turn for turn in turns) == 1


async def test_work_goes_on_after_the_database_drops_every_connection(department, request, database):
    """As when Postgres restarts while a worker is in the middle of its task."""
    backend = await make_backend(request, "real")

    async def worker(request, call):
        db = await asyncpg.connect(database)
        await db.execute("select pg_terminate_backend(pid) from pg_stat_activity where pid <> pg_backend_pid() and usename = 'postgres'")
        await db.close()
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager_of("Build it"), "worker": worker}, backend=backend)
    assert "worker reports done" in await run_request(rt)
    await backend.close()


async def test_a_message_holds_ids_and_not_the_prompt(department, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    await send_request(backend, rt.names, "manager", "Build the secret project")
    delivery = await backend.bus.pull(rt.names.requests("manager"), "requests-manager", 2)
    assert b"secret" not in delivery.data and b"task-" in delivery.data


async def test_a_result_on_a_route_goes_on_once_when_the_copy_dies_in_between(department, backend, monkeypatch):
    add_agent(department, "tester", "Tests work, for tests.")
    edit_project(department, routes=[{"from": "worker", "on": "done", "to": "tester"}])
    tested = []

    async def manager(request, call):
        if is_new(request):
            await call("assign_task", role="worker", task="build")
        elif "tester reports" in request.prompt:
            await call("finish", status="blocked", summary="tested")
        return "ok"

    async def worker(request, call):
        return await call("finish_task", status="done", summary="ok")

    async def tester(request, call):
        tested.append(1)
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker, "tester": tester}, backend=backend)
    fail_once(monkeypatch, rt, "report_back")
    assert await run_request(rt) == "tested"
    assert len(tested) == 1


async def test_a_turn_that_fails_for_good_is_saved_as_blocked_with_the_reason(department, backend):
    async def manager(request, call):
        raise RuntimeError("max budget exceeded")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]):
        request_id = await send_request(backend, rt.names, "manager", "x")
        stream = outbox(backend.bus, rt.names, request_id, from_start=True)
        env = await asyncio.wait_for(anext(stream), TIMEOUT)
        with contextlib.suppress(Exception):
            await stream.aclose()
    task = await backend.records.latest_task(env.reply_to)
    assert (task.status, task.is_finished) == ("blocked", False) and "budget" in task.details["failure"]["failed"]
    assert await backend.records.request_status(request_id) == "blocked"
