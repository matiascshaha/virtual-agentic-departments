"""Job addresses are made by the code, not by the agents (R46)."""

from __future__ import annotations

import asyncio

import pytest
import yaml
from conftest import add_agent, make_runtime
from test_flow import TIMEOUT, collect_until_final, running, wait_closed
from test_worker_mail import job_address, run_request

from vdept.channels.terminal import send_request
from vdept.messages.envelope import Envelope
from vdept.messages.naming import JobKey
from vdept.runtime.jobs import JobRecord
from vdept.runtime.manager import JobWorker


def is_new(request) -> bool:
    return "A person sent a new request" in request.prompt


def edit_project(department, **changes) -> None:
    path = department / "project.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(path.read_text()) | changes, sort_keys=False))


async def test_the_same_name_twice_starts_two_jobs_that_run_at_once(department):
    addresses, sessions = [], []
    both = asyncio.Barrier(2)

    async def manager(request, call):
        if is_new(request):
            for task in ("build it", "document it"):
                addresses.append(job_address(await call("assign_task", role="worker", task=task, name="api")))
            addresses.append(job_address(await call("assign_task", role="worker", task="no name")))
            return "assigned"
        if request.prompt.count("(open)") == 0:
            await call("finish", status="blocked", summary="all back")
        return "noted"

    async def worker(request, call):
        sessions.append(request.session_id)
        if "no name" not in request.prompt:
            await asyncio.wait_for(both.wait(), TIMEOUT)  # passes only if both run at the same time
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt), running(make_runtime(department, {"worker": worker}, backend=rt.backend, copy_id="b")[0], ["worker"]):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert seen[-1].payload["summary"] == "all back"
    assert len(set(addresses)) == 3 and len(set(sessions)) == 3


async def test_a_job_goes_on_only_by_the_address_the_manager_was_given(department):
    sessions, replies, prompts = [], [], []

    async def manager(request, call):
        prompts.append(request.prompt)
        if is_new(request):
            replies.append(await call("assign_task", role="worker", task="build", name="api"))
            return "assigned"
        address = job_address(replies[0])
        if len(sessions) == 1:
            replies.append(await call("assign_task", role="worker", task="more", job=address[:-1]))
            replies.append(await call("send_message", to=address[:-1], text="hi"))
            replies.append(await call("assign_task", role="worker", task="more", job=address))
            return "assigned again"
        await call("finish", status="blocked", summary="both done")
        return "reported"

    async def worker(request, call):
        sessions.append(request.session_id)
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    assert await run_request(rt) == "both done"
    address = job_address(replies[0])
    assert replies[1].startswith("ERROR") and address in replies[1]
    assert replies[2].startswith("ERROR: there is no job")
    assert job_address(replies[3]) == address
    assert len(sessions) == 2 and len(set(sessions)) == 1
    assert "Jobs you started: none." in prompts[0] and f"- {address} (reported back)" in prompts[1]


async def test_two_scopes_with_one_name_are_separate_and_a_finished_one_takes_no_mail(department):
    replies = []

    async def manager(request, call):
        p = request.prompt
        if is_new(request):
            replies.append(await call("delegate_scope", name="payments", task="part one"))
            return "delegated"
        if "reports done" in p and len(replies) == 1:
            address = job_address(replies[0])
            await wait_closed(rt, address)
            replies.append(await call("send_message", to=address, text="add refunds"))
            replies.append(await call("delegate_scope", name="payments", task="part two"))
            return "delegated again"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        await call("finish", status="done", summary="part done" if "gave you the scope" in p else "all done")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager})
    assert await run_request(rt) == "all done"
    assert "is already finished" in replies[1]
    assert job_address(replies[0]) != job_address(replies[2])


async def test_the_limit_counts_open_jobs_and_a_report_frees_one(department):
    edit_project(department, limits={"max_depth": 3, "max_reports": 1})
    replies = []

    async def manager(request, call):
        if is_new(request):
            replies.append(await call("assign_task", role="worker", task="one"))
            replies.append(await call("assign_task", role="worker", task="two"))
            replies.append(await call("assign_task", role="worker", task="more of one", job=job_address(replies[0])))
            return "assigned"
        if "(open)" in request.prompt:
            return "one task is still open"
        if len(replies) == 3:
            replies.append(await call("assign_task", role="worker", task="two"))
            return "assigned"
        await call("finish", status="blocked", summary="all done")
        return "reported"

    async def worker(request, call):
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    assert await run_request(rt) == "all done"
    assert [r.startswith("ERROR") for r in replies] == [False, True, False, False]


async def test_a_repeated_turn_is_told_so_and_sees_the_jobs_it_started(department):
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        if len(prompts) == 1:
            await call("assign_task", role="worker", task="build", name="api")
            raise RuntimeError("the model API is down")
        await call("finish", status="blocked", summary="seen")
        return "reported"

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt, ["manager"]):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert "that turn did not finish" not in prompts[0]
    assert "that turn did not finish" in prompts[1]
    assert f"- {req}/main/worker.api-" in prompts[1] and "(open)" in prompts[1]


async def test_a_task_that_could_not_be_sent_is_not_listed_as_open(department, monkeypatch):
    replies = []

    async def manager(request, call):
        if is_new(request):
            try:
                replies.append(await call("assign_task", role="worker", task="build"))
            except ConnectionError as e:
                replies.append(f"ERROR: {e}")
        await call("finish", status="blocked", summary="stopped")
        return "reported"

    rt, _ = make_runtime(department, {"manager": manager})
    send = rt.send

    async def broken(subject, env):
        if subject == rt.names.tasks("worker"):
            raise ConnectionError("no bus")
        await send(subject, env)

    monkeypatch.setattr(rt, "send", broken)
    async with running(rt, ["manager"]):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert "no bus" in replies[0]
    assert (await rt.get_record(f"{req}/main/manager")).reports == []


async def test_a_routed_result_keeps_the_task_open_until_the_next_role_reports(department):
    add_agent(department, "tester", "Tests work, for tests.")
    edit_project(department, routes=[{"from": "worker", "on": "done", "to": "tester"}])
    prompts = []

    async def manager(request, call):
        if is_new(request):
            await call("assign_task", role="worker", task="build", name="api")
            return "assigned"
        prompts.append(request.prompt)
        if "tester reports" in request.prompt:
            await call("finish", status="blocked", summary="tested")
        return "noted"

    async def done(request, call):
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": done, "tester": done})
    assert await run_request(rt) == "tested"
    first, last = prompts
    jobs = [line for line in first.splitlines() if line.startswith("- ")]
    assert ["reported back" in jobs[0], "/tester.api-" in jobs[1], "(open)" in jobs[1]] == [True, True, True]
    assert "(open)" not in last


@pytest.fixture
def noting(department):
    """A manager job's bookkeeping, without a running department."""
    rt, _ = make_runtime(department, {})
    job = JobKey("req-1", "main", "manager")
    runner = type("Runner", (), {"rt": rt, "agent": rt.registry.agents["manager"]})()
    return JobWorker(runner, job), JobRecord(job=str(job), role="manager", reply_to=None, branch="b")


def report(kind: str, job: str, task_id: str | None, **payload) -> Envelope:
    return Envelope(type=f"task.{kind}", request_id="req-1", task_id=task_id, from_="x", to="manager", payload={"job": job, **payload})


def test_a_report_that_arrives_twice_does_not_open_a_finished_job_again(noting):
    worker, record = noting
    record.add_task("t1", "req-1/main/worker.a")
    first = report("done", "req-1/main/worker.a", "t1", routed_job="req-1/main/tester.a")
    assert worker.note_report(record, first) and record.open_jobs == {"req-1/main/tester.a"}
    assert not worker.note_report(record, first) and record.open_jobs == {"req-1/main/tester.a"}
    assert worker.note_report(record, report("done", "req-1/main/tester.a", "t1")) and record.open_jobs == set()
    assert not worker.note_report(record, first) and record.open_jobs == set()


def test_a_repeated_report_does_not_close_the_jobs_next_task(noting):
    worker, record = noting
    job = "req-1/main/worker.a"
    record.add_task("t1", job)
    record.add_task("t2", job)
    assert worker.note_report(record, report("done", job, "t1"))
    assert not worker.note_report(record, report("done", job, "t1")) and record.open_jobs == {job}


def test_a_blocked_scope_stays_open_until_it_is_done(noting):
    worker, record = noting
    scope = "req-1/payments-1/manager"
    record.add_task("s1", scope)
    assert not worker.note_report(record, report("blocked", scope, None)) and record.open_jobs == {scope}
    assert worker.note_report(record, report("done", scope, None)) and record.open_jobs == set()
