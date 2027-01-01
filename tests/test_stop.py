"""A person stops a request, and it goes on when they write again (R68)."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import make_backend, make_runtime, read_remote_file
from test_flow import TIMEOUT, running
from test_pull_requests import until
from typer.testing import CliRunner

from vdept.channels.terminal import send_reply, send_request
from vdept.cli import app
from vdept.records.base import STOPPED, Agent, Pull, Stop, Task
from vdept.runtime import backlog as goals
from vdept.runtime.backlog import standing, start_next

DONE = "## Success criteria\n\n- [x] review: ok\n"
FAST = {"stop_every": 0.05}


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


async def forever():
    await asyncio.sleep(3600)


def writes_and_never_ends(started: asyncio.Event):
    async def worker(request, call):
        if "wrote to you" in request.prompt or "Again" in request.prompt:
            return await call("finish_task", status="done", summary="Finished it after all")
        (request.cwd / "repos" / "backend" / "half.txt").write_text("half\n")
        started.set()
        await forever()

    return worker


async def stop(rt, request_id: str) -> bool:
    return await rt.records.stop(request_id, rt.registry.managers())


async def write(rt, to: str, text: str):
    return await send_reply(rt.backend, rt.names, rt.registry.managers(), to, text)


async def test_a_stop_cuts_a_worker_off_keeps_its_work_and_waits_for_the_person(department, remotes, backend):
    started, prompts = asyncio.Event(), []

    async def manager(request, call):
        prompts.append(request.prompt)
        if "A person sent" in request.prompt:
            return await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])
        if "The person wrote" in request.prompt:
            worker = re.search(r"worker-[0-9a-f]{10}", request.prompt)[0]
            return await call("assign_task", role="worker", task="Again", agent=worker, repos=["backend"])
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="It is there")

    rt, _ = make_runtime(department, {"manager": manager, "worker": writes_and_never_ends(started)}, backend=backend, **FAST)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
        await asyncio.wait_for(started.wait(), TIMEOUT)

        async def manager_sleeps():  # or the stop cuts its first turn off too, and it reads the request again
            boss = await rt.records.first_manager(request_id)
            return not await rt.backend.bus.has_messages(rt.names.mailbox(boss.id))

        await until(manager_sleeps)
        assert await stop(rt, request_id)
        assert not await stop(rt, request_id), "it is stopped already"

        async def worker():
            return next(m for m in (await rt.records.overview(request_id)).members if m.agent.role == "worker")

        async def is_free():
            member = await worker()
            return member.agent.machine is None and member.runs[-1].result == "stopped"

        await until(is_free)
        member = await worker()
        assert (member.agent.status, member.task.result, member.is_open) == ("blocked", STOPPED, False)
        assert read_remote_file(remotes / "backend.git", member.agent.branch, "half.txt") == "half\n", "its work so far is pushed"
        assert (await rt.records.overview(request_id)).requests[0].status == "stopped"
        await asyncio.sleep(0.5)
        assert len(prompts) == 1, "nobody works on it, and the manager does not hear of the cut-off worker"

        await write(rt, request_id, "Go on, but only with the cart")

        async def is_done():
            return await rt.records.request_status(request_id) == "done"

        await until(is_done)
    assert "had stopped all work" in prompts[1] and "Go on, but only with the cart" in prompts[1] and "Build a shop" in prompts[1]
    assert "had stopped" not in prompts[2] and "before the person stopped" not in prompts[2], "only what is from before the stop needs that"
    assert await rt.records.stopped(request_id) == Stop(False, 1, (await rt.records.stopped(request_id)).resumed_by)


async def test_a_stop_between_two_tries_loses_nothing(department, backend):
    """No machine is at work on the task then, so nobody can push it."""
    tries, seen = [], []

    async def manager(request, call):
        if "A person sent" in request.prompt:
            return await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])
        if "The person wrote" in request.prompt:
            worker = re.search(r"worker-[0-9a-f]{10}", request.prompt)[0]
            return await call("assign_task", role="worker", task="Again", agent=worker, repos=["backend"])
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="It is there")

    async def worker(request, call):
        file = request.cwd / "repos" / "backend" / "half.txt"
        if not tries:
            file.write_text("half\n")
            tries.append(1)
            raise RuntimeError("overloaded")
        seen.append(file.read_text() if file.exists() else None)
        return await call("finish_task", status="done", summary="Finished it")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend, retry_base=30, **FAST)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")

        async def waits_for_its_next_try():
            members = (await rt.records.overview(request_id)).members
            return any(m.agent.role == "worker" and m.runs and m.runs[-1].result == "failed" and not m.agent.machine for m in members)

        await until(waits_for_its_next_try)
        task_id = next(m.task.id for m in (await rt.records.overview(request_id)).members if m.agent.role == "worker")
        await stop(rt, request_id)
        assert await rt.records.unpushed(task_id)
        await write(rt, request_id, "Go on")

        async def is_done():
            return await rt.records.request_status(request_id) == "done"

        await until(is_done)
        assert seen == ["half\n"] and await rt.records.unpushed(task_id) == {}


async def test_a_stop_cuts_off_a_manager_also_when_the_person_writes_at_once(department, remotes, backend):
    started, prompts = asyncio.Event(), []

    async def manager(request, call):
        prompts.append(request.prompt)
        if len(prompts) == 1:
            await call("update_plan", markdown="## Steps\n\n| # | Step | Status |\n| - | - | - |\n| 1 | A shop | working |\n")
            (request.cwd / "repos" / "backend" / "mine.txt").write_text("mine\n")
            started.set()
            await forever()
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="Only the cart is there")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, **FAST)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
        await asyncio.wait_for(started.wait(), TIMEOUT)
        await stop(rt, request_id)
        boss, _ = await write(rt, request_id, "Only the cart")

        async def is_done():
            return await rt.records.request_status(request_id) == "done"

        await until(is_done)
        [member] = (await rt.records.overview(request_id)).members
    assert [run.result for run in member.runs] == ["stopped", "done"]
    assert len(prompts) == 2 and "Only the cart" in prompts[1], "the message it was cut off from is not handled again"
    assert "Build a shop" in prompts[1], "its session may not hold the request yet"
    assert read_remote_file(remotes / "backend.git", boss.branch, "mine.txt") == "mine\n"


async def test_what_waits_for_its_turn_does_not_start_and_old_mail_does_not_carry_on(department, backend):
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        return "read"

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, **FAST)
    request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
    await stop(rt, request_id)
    async with running(rt):
        await asyncio.sleep(0.6)
        assert prompts == []
        await write(rt, request_id, "Build a cart instead")

        async def has_read_both():
            return len(prompts) >= 2

        await until(has_read_both)
    assert "from before the person stopped" in prompts[0] and "Build a cart instead" in prompts[0] and "Build a shop" in prompts[0]
    assert "had stopped all work" in prompts[1]


async def test_a_manager_that_takes_its_mail_just_as_the_person_stops_keeps_it(department, backend, monkeypatch):
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        return "read"

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, **FAST)
    request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
    boss = await rt.records.first_manager(request_id)
    pull, stops = rt.backend.bus.pull, []

    async def pull_and_stop(subject, *args):
        delivery = await pull(subject, *args)
        if delivery and subject == rt.names.mailbox(boss.id) and not stops:
            stops.append(await stop(rt, request_id))
        return delivery

    monkeypatch.setattr(rt.backend.bus, "pull", pull_and_stop)
    async with running(rt):
        await asyncio.sleep(1)
        assert stops == [True] and prompts == []
        await write(rt, request_id, "Go on")

        async def has_read_both():
            return len(prompts) >= 2

        await until(has_read_both)
    assert "Build a shop" in prompts[0] and "Go on" in prompts[0] and "did not finish" not in prompts[0]


async def test_a_code_review_that_a_stop_cut_off_did_not_crash(department, remotes, backend, monkeypatch):
    started = asyncio.Event()

    async def manager(request, call):
        return await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])

    async def worker(request, call):
        (request.cwd / "repos" / "backend" / "a.txt").write_text("a\n")
        return await call("finish_task", status="done", summary="Built it")

    async def ask(question):
        started.set()
        await forever()

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend, **FAST)
    monkeypatch.setattr(harness, "ask", ask)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
        await asyncio.wait_for(started.wait(), TIMEOUT)
        await stop(rt, request_id)

        async def results():
            worker = next(m for m in (await rt.records.overview(request_id)).members if m.agent.role == "worker")
            return worker.agent.machine is None and [(run.about, run.result) for run in worker.runs]

        assert await until(results) == [("", "done"), ("code review", "stopped")]


async def test_a_lower_manager_that_only_waited_goes_on_when_its_manager_writes_to_it(department, backend):
    started, prompts = asyncio.Event(), []

    async def manager(request, call):
        is_below = "Parent: manager-" in request.prompt
        prompts.append((is_below, request.prompt))
        if "A person sent" in request.prompt:
            return await call("delegate_scope", name="payments", task="Build payments")
        if "gave you the scope" in request.prompt:
            return await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])
        if is_below:
            await call("update_plan", markdown=DONE)
            return await call("finish", status="done", summary="payments are there")
        if "The person wrote" in request.prompt:
            below = re.search(r"manager-[0-9a-f]{10}", request.prompt.split("Agents you started")[1])[0]
            return await call("send_message", to=below, text="Go on without refunds")
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="It is there")

    rt, _ = make_runtime(department, {"manager": manager, "worker": writes_and_never_ends(started)}, backend=backend, **FAST)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
        await asyncio.wait_for(started.wait(), TIMEOUT)

        async def is_idle():
            return all(m.runs[-1].result for m in (await rt.records.overview(request_id)).members if m.agent.role == "manager")

        await until(is_idle)
        await stop(rt, request_id)
        below = next(m for m in (await rt.records.overview(request_id)).members if m.agent.role == "manager" and m.agent.manager_id)
        assert (below.agent.status, below.task.result, below.is_open) == ("blocked", STOPPED, True)
        await write(rt, request_id, "Go on, without refunds")

        async def is_done():
            return await rt.records.request_status(request_id) == "done"

        await until(is_done)
    assert [is_below for is_below, _ in prompts] == [False, True, False, True, False]


async def test_the_manager_hears_that_the_person_wrote_to_another_agent(department, backend, monkeypatch):
    started, prompts = asyncio.Event(), []

    async def manager(request, call):
        prompts.append(request.prompt)
        if "A person sent" in request.prompt:
            return await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="It is there")

    rt, _ = make_runtime(department, {"manager": manager, "worker": writes_and_never_ends(started)}, backend=backend, **FAST)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
        await asyncio.wait_for(started.wait(), TIMEOUT)
        await stop(rt, request_id)
        worker = next(m.agent for m in (await rt.records.overview(request_id)).members if m.agent.role == "worker")
        monkeypatch.setattr("vdept.runtime.manager.send_unsent", AsyncMock())  # no manager may be running that would send it later
        await write(rt, worker.id, "Euros, please")

        async def is_done():
            return await rt.records.request_status(request_id) == "done"

        await until(is_done)
    assert "had stopped all work" in prompts[1] and f"They wrote this to agent {worker.id}" in prompts[1] and "Euros, please" in prompts[1]


async def test_a_manager_that_was_cut_off_is_not_blocked_once_the_person_writes_to_a_worker(department, backend):
    started, turns = asyncio.Event(), []

    async def manager(request, call):
        turns.append(request.prompt)
        if len(turns) == 1:
            await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])
            await started.wait()
            await forever()
        if len(turns) == 2:
            await call("assign_task", role="worker", task="Build it again", name="another", repos=["backend"])
        return "waiting"

    async def worker(request, call):
        started.set()
        await forever()

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend, insists=False, **FAST)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
        await asyncio.wait_for(started.wait(), TIMEOUT)
        await stop(rt, request_id)
        boss = await rt.records.first_manager(request_id)

        async def is_cut_off():
            return (await rt.records.latest_task(boss.id)).result == STOPPED

        await until(is_cut_off)
        builder = next(m.agent for m in (await rt.records.overview(request_id)).members if m.agent.role == "worker")
        await write(rt, builder.id, "Go on, in euros")

        async def has_ended_its_turn():
            members = (await rt.records.overview(request_id)).members
            return len(turns) == 2 and len(members) == 3 and not await rt.backend.bus.has_messages(rt.names.mailbox(boss.id))

        await until(has_ended_its_turn)
        status = await rt.records.request_status(request_id)
        await stop(rt, request_id)  # or the workers would never end
    assert status == "working"


async def test_a_stop_just_before_the_second_try_of_a_lower_manager_loses_nothing(department, backend, monkeypatch):
    tries = []

    async def manager(request, call):
        if "A person sent" in request.prompt:
            return await call("delegate_scope", name="payments", task="Build payments")
        if "Parent: manager-" not in request.prompt:
            return "noted"
        tries.append(request.prompt)
        if len(tries) == 1:
            raise RuntimeError("overloaded")
        return "read"

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, retry_base=0.05, **FAST)
    pull, stops = rt.backend.bus.pull, []

    async def pull_and_stop(subject, *args):
        delivery = await pull(subject, *args)
        if delivery and delivery.num_delivered > 1 and b"task.assigned" in delivery.data and not stops:
            stops.append(await stop(rt, request_id))
        return delivery

    monkeypatch.setattr(rt.backend.bus, "pull", pull_and_stop)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")

        async def is_stopped():
            return bool(stops)

        await until(is_stopped)
        await asyncio.sleep(0.5)
        assert stops == [True] and len(tries) == 1
        await write(rt, request_id, "Go on")

        async def is_back():
            return len(tries) >= 2

        await until(is_back)
    assert "gave you the scope" in tries[1] and "did not finish" in tries[1]


async def test_a_task_given_out_just_before_the_stop_never_starts(department, backend):
    worked = []

    async def worker(request, call):
        worked.append(request.prompt)
        return await call("finish_task", status="done", summary="did it")

    rt, _ = make_runtime(department, {"worker": worker}, backend=backend, **FAST)
    request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
    boss = await rt.records.first_manager(request_id)
    await stop(rt, request_id)
    lock = await rt.records.take(boss.id, "a machine")
    late = Task("worker-1", "Build it")
    await rt.records.start(lock, Agent("worker-1", request_id, "worker", "b", boss.id), late)
    await rt.send_task(late)
    async with running(rt, ["worker"]):

        async def has_ended():
            return (await rt.records.get_task(late.id)).is_finished

        await until(has_ended)
    assert worked == [] and (await rt.records.get_task(late.id)).status == "blocked"


async def test_its_pull_requests_are_left_alone_until_it_goes_on(department, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
    boss = await rt.records.first_manager(request_id)
    lock = await rt.records.take(boss.id, "a machine")
    await rt.records.save_pull(Pull("https://github.com/acme/backend/pull/1", boss.id, "backend", 1, "b", "c1"), lock)
    await stop(rt, request_id)
    assert await rt.records.due_pulls(0) == []
    await write(rt, request_id, "Go on")
    assert [pull.number for pull in await rt.records.due_pulls(0)] == [1]


async def test_a_stopped_goal_makes_room_for_the_next(department, backend, monkeypatch):
    from vdept.department.config import Backlog

    monkeypatch.setattr(goals, "SETTLED", timedelta(0))
    rt, _ = make_runtime(department, {}, backend=backend)
    project = rt.project.model_copy(update={"backlog": Backlog()})
    for text in ("First", "Second"):
        await rt.records.add_goal(text)
    managers = rt.registry.managers()
    [first] = await start_next(project, backend, rt.names, managers)
    assert await start_next(project, backend, rt.names, managers) == []
    await stop(rt, first)
    now = await standing(backend, rt.names, managers)
    assert [goal.text for goal in now.waiting_for_person] == ["First"]
    assert len(await start_next(project, backend, rt.names, managers)) == 1


async def test_a_request_that_is_done_cannot_be_stopped(department, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")
    lock = await rt.records.take((await rt.records.first_manager(request_id)).id, "a machine")
    task = await rt.records.latest_task(lock.agent_id)
    await rt.records.report(lock, task.id, "done", "ok", finished=True, agent_status="working")
    await rt.records.close(lock)
    assert not await stop(rt, request_id) and await rt.records.stopped(request_id) == Stop()


async def test_vd_stop(request, department, nats_url, database):
    backend = await make_backend(request, "real")
    rt, _ = make_runtime(department, {}, backend=backend)
    request_id = await send_request(rt.backend, rt.names, "manager", "Build a shop")

    def vd_stop(*args):
        return CliRunner().invoke(app, ["stop", *args, "-p", str(department), "--nats", nats_url, "--database", database])

    first, again, unknown = [await asyncio.to_thread(vd_stop, id_) for id_ in (request_id, request_id, "req-nope")]
    assert first.exit_code == 0 and f"Stopped {request_id}" in first.output
    assert again.exit_code == 1 and "stopped already" in again.output
    assert unknown.exit_code == 1 and "no request" in unknown.output
    assert (await backend.records.stopped(request_id)).is_stopped
    await backend.close()
