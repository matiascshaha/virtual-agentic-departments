"""Whole-department flows with scripted agents in place of the model."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

import pytest
import yaml
from conftest import add_agent, edit_header, make_runtime, read_remote_file

from vdept.backends.memory import memory_backend
from vdept.backends.nats import nats_backend
from vdept.channels.terminal import is_final, outbox, send_request
from vdept.department.config import load_agent
from vdept.harness.base import HarnessRequest
from vdept.messages.envelope import Event
from vdept.messages.naming import JobKey, Names
from vdept.runtime.department import start

TIMEOUT = 30


async def collect_until_final(rt, request_id: str) -> list:
    seen = []
    stream = outbox(rt.backend.bus, rt.names, request_id, from_start=True)
    try:
        async for env in stream:
            seen.append(env)
            if is_final(env) or env.type == "task.blocked":
                break
    finally:
        await stream.aclose()
    return seen


async def wait_closed(rt, job: str) -> None:
    """The manager reports before it marks the scope closed (a crash in between re-reports rather than losing it)."""
    for _ in range(100):
        record = await rt.get_record(job)
        if record and record.status == "closed":
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{job} never closed")


async def events(rt) -> list[Event]:
    out = []

    async def read():
        async for data in rt.backend.bus.subscribe(rt.names.events, from_start=True):
            out.append(Event.model_validate_json(data))

    task = asyncio.create_task(read())
    await asyncio.sleep(0.2)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return out


@contextlib.asynccontextmanager
async def running(rt, roles=None):
    stop = asyncio.Event()
    tasks = start(rt, stop, roles)
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)


PLAN = """# Plan

## Steps

| # | Step | Owner | Status |
| --- | --- | --- | --- |
| 1 | hello.txt | worker.hello | {dev} |
| 2 | review | worker.review | {rev} |

## Success criteria

- [ ] run backend: test -f hello.txt
- [{tick}] review: hello.txt is approved
"""


def manager_script(log: list[str]):
    async def script(request, call):
        p = request.prompt
        if "A person sent a new request" in p:
            log.append(await call("update_plan", markdown=PLAN.format(dev="assigned", rev="todo", tick=" ")))
            log.append(await call("check_criteria"))
            log.append(await call("finish", status="done", summary="too early"))  # refused: criteria unmet
            log.append(await call("assign_task", role="worker", task="Add hello.txt", repos=["backend"], worker="hello"))
            return "planned"
        if "reports done" in p and "/worker.hello" in p:
            log.append(
                await call("assign_task", role="worker", task="Review hello.txt on the team branch", repos=["backend"], worker="review")
            )
            return "sent to review"
        if "reports done" in p and "/worker.review" in p:
            log.append(await call("update_plan", markdown=PLAN.format(dev="done", rev="done", tick="x")))
            log.append(await call("merge", repo="backend"))
            log.append(await call("finish", status="done", summary="hello.txt is on main"))
            return "finished"
        raise AssertionError(f"unexpected prompt: {p[:200]}")

    return script


async def worker(request, call):
    """One general worker: the task says whether to build or to review."""
    hello = request.cwd / "repos" / "backend" / "hello.txt"
    if "Review hello.txt" in request.prompt:
        assert hello.exists(), "the reviewing worker sees the team branch"
        return await call("finish_task", status="done", summary="approved")
    hello.write_text("hello\n")
    return await call("finish_task", status="done", summary="added hello.txt")


async def test_each_agent_is_given_the_text_of_its_file_and_its_skills(department, remotes):
    given: dict[str, HarnessRequest] = {}

    def remember(script):
        async def run(request, call):
            given[request.agent.name] = request
            return await script(request, call)

        return run

    rt, _ = make_runtime(department, {"manager": remember(manager_script([])), "worker": remember(worker)})
    rt.skills_dir = department / "gathered"
    for name in ("manager", "worker"):
        (rt.skills_dir / name).mkdir(parents=True)
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Add a hello file")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    for name in ("manager", "worker"):
        assert load_agent(department / "agents" / f"{name}.md").prompt.strip() in given[name].system_prompt
        assert given[name].skills == rt.skills_dir / name


async def test_request_planned_built_reviewed_merged(department, remotes):
    log: list[str] = []
    rt, harness = make_runtime(department, {"manager": manager_script(log), "worker": worker})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Add a hello file")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
        await wait_closed(rt, f"{req}/main/manager")

    final = seen[-1]
    assert is_final(final), [e.type for e in seen]
    assert final.payload["summary"] == "hello.txt is on main"
    assert log[1].startswith("Not all criteria are met"), log[1]
    assert "[FAIL] run backend: test -f hello.txt" in log[1] and "[FAIL] hello.txt is approved" in log[1], log[1]
    assert log[2].startswith("ERROR: You cannot finish as done"), log[2]
    assert "Merged" in log[-2], log[-2]

    # The code is on main, the team branch exists only where work happened, and the plan is in the context repo.
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
    assert read_remote_file(remotes / "backend.git", f"{req}/main", "hello.txt") == "hello\n"
    assert read_remote_file(remotes / "shared.git", f"{req}/main", "README.md") is None
    plan = read_remote_file(remotes / "context.git", "main", f"{req}/main/plan.md")
    assert plan is not None and "- [x] review" in plan

    agents = [a for a, _ in harness.calls]
    assert agents == ["manager", "worker", "manager", "worker", "manager"]
    record = await rt.get_record(f"{req}/main/manager")
    assert record.status == "closed" and record.reports == ["worker.hello", "worker.review"]

    evs = await events(rt)
    done = [(e.agent, e.type) for e in evs if e.type in ("done", "failed", "blocked")]
    assert done == [("worker", "done"), ("worker", "done"), ("manager", "done")]
    assert sum(e.cost_usd for e in evs) > 0


async def test_failing_worker_is_retried_then_reported_blocked(department):
    attempts = []

    async def flaky(request, call):
        attempts.append(1)
        raise RuntimeError("the model API is down")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="worker", task="anything", repos=["backend"])
            return "assigned"
        assert "worker reports blocked" in request.prompt
        assert "Failure details: tried 4 attempt(s)" in request.prompt
        await call("finish", status="blocked", summary="the worker keeps failing")
        return "escalated"

    rt, _ = make_runtime(department, {"manager": manager, "worker": flaky})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert seen[-1].type == "task.blocked" and seen[-1].payload["summary"] == "the worker keeps failing"
    assert len(attempts) == 4  # the first try and 3 retries (the header's default)
    assert any(e.type == "failed" and e.agent == "worker" for e in await events(rt))


async def test_budget_errors_are_not_retried(department):
    attempts = []

    async def broke(request, call):
        attempts.append(1)
        raise RuntimeError("max budget exceeded")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="worker", task="anything")
            return "assigned"
        await call("finish", status="blocked", summary=request.prompt.split("\n")[2])
        return "escalated"

    rt, _ = make_runtime(department, {"manager": manager, "worker": broke})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert len(attempts) == 1
    assert "budget" in seen[-1].payload["summary"]


@pytest.mark.parametrize("bus", ["memory", "nats"])
async def test_manager_job_taken_over_after_its_copy_dies(department, bus, request):
    """Copy A hangs mid-turn without renewing; its lease expires and copy B takes the job, resuming the session."""
    if bus == "memory":
        backend = memory_backend(lease_ttl=1.0, ack_wait=1.5)
    else:
        backend = await nats_backend(request.getfixturevalue("nats_url"), Names("demo"), lease_ttl=1.0, ack_wait=1.5)
    hung = asyncio.Event()
    resumed = []

    async def stuck(request, call):
        await rt_a.sessions.append({"project_key": "x", "session_id": request.session_id}, [{"uuid": "1", "type": "user"}])
        hung.set()
        await asyncio.Event().wait()  # never returns: the copy is dead to the department
        return ""

    async def healthy(request, call):
        resumed.append(request.resume)
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: nothing to do\n")
        await call("finish", status="done", summary="taken over and finished")
        return "done"

    rt_a, _ = make_runtime(department, {"manager": stuck}, backend=backend, renew_every=60.0, copy_id="copy-a")
    rt_b, _ = make_runtime(department, {"manager": healthy}, backend=backend, renew_every=0.2, copy_id="copy-b")
    async with running(rt_a, ["manager"]):
        req = await send_request(backend.bus, rt_a.names, "manager", "x")
        await asyncio.wait_for(hung.wait(), TIMEOUT)
        async with running(rt_b, ["manager"]):
            seen = await asyncio.wait_for(collect_until_final(rt_b, req), TIMEOUT)
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "taken over and finished"
    assert resumed == [True]
    assert any(e.type == "started" and e.copy_id == "copy-b" for e in await events(rt_b))
    await backend.close()


async def test_relationships_limit_who_may_message_whom(department):
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["relationships"] = [{"agent": "worker", "can_message": ["manager"]}]
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    replies = []

    async def dev(request, call):
        replies.append(await call("send_message", to="worker", text="please test"))
        replies.append(await call("send_message", to="human", text="hi"))
        replies.append(await call("send_message", to=request.prompt.split("Your manager's job address: ")[1].rstrip(".\n"), text="fyi"))
        return await call("finish_task", status="done", summary="ok")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="worker", task="x")
            return "assigned"
        if "Message from worker" in request.prompt:
            return "noted"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        await call("finish", status="done", summary="ok")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager, "worker": dev})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert replies[0].startswith("ERROR: you may not message worker")
    assert replies[1].startswith("ERROR: you may not message people")
    assert replies[2].startswith("Sent to")


async def test_scope_delegation_respects_max_depth(department):
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["limits"] = {"max_depth": 2, "max_reports": 10}
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    replies = []

    async def manager(request, call):
        p = request.prompt
        if "A person sent a new request" in p:
            replies.append(await call("delegate_scope", scope="payments", task="build payments"))
            return "delegated"
        if "gave you the scope `payments`" in p:
            replies.append(await call("delegate_scope", scope="refunds", task="too deep"))
            await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
            await call("finish", status="done", summary="payments done")
            return "done"
        assert "manager reports done" in p and "payments done" in p
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: payments approved\n")
        await call("finish", status="done", summary="all done")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "payments")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "all done"
    assert replies[0].startswith(f"Delegated scope 'payments'. Its manager's job address is {JobKey(req, 'payments', 'manager')}")
    assert replies[1].startswith("ERROR: that would be 3 levels")


async def wait_open(rt, job: str) -> None:
    for _ in range(100):
        if await rt.get_record(job):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{job} never opened")


def add_second_manager(root: Path, name: str) -> None:
    add_agent(root, name, "A second kind of manager, for tests.")
    edit_header(root, name, "kind: manager")


async def test_a_finished_scope_takes_no_more_work(department):
    add_second_manager(department, "lead")
    replies = []

    async def manager(request, call):
        p = request.prompt
        if "A person sent a new request" in p:
            await call("delegate_scope", scope="payments", task="build payments")
            return "delegated"
        if "reports done" in p and "first part done" in p:
            address = p.split("job ")[1].split(")")[0]
            await wait_closed(rt, address)
            replies.append(await call("delegate_scope", scope="Payments", task="add refunds"))
            replies.append(await call("delegate_scope", scope="payments", task="add refunds", manager="lead"))
            replies.append(await call("send_message", to=address, text="add refunds"))
            replies.append(await call("delegate_scope", scope="payments-2", task="add refunds"))
            return "delegated again"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        summary = "first part done" if "scope `payments`" in p else "refunds done" if "scope `payments-2`" in p else "all done"
        await call("finish", status="done", summary=summary)
        return "done"

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "payments")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "all done"
    assert replies[0].startswith("ERROR: the scope 'payments' is already finished")
    assert replies[1].startswith("ERROR: the scope 'payments' is already finished")
    assert replies[2].startswith(f"ERROR: {req}/payments/manager is already finished")
    assert replies[3].startswith("Delegated scope 'payments-2'")


async def test_a_scope_name_belongs_to_the_manager_that_used_it_first(department):
    add_second_manager(department, "lead")
    replies = []

    async def manager(request, call):
        p = request.prompt
        if "A person sent a new request" in p:
            await call("delegate_scope", scope="payments", task="build payments")
            await wait_open(rt, f"{p.split('entry manager for request ')[1].split('.')[0]}/payments/manager")
            replies.append(await call("delegate_scope", scope="payments", task="and refunds"))
            replies.append(await call("delegate_scope", scope="payments", task="and refunds", manager="lead"))
            return "delegated"
        if "gave you the scope `payments`" in p and "build payments" in p:
            replies_from_child.append(await call("delegate_scope", scope="main", task="take this back"))
            return "waiting"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        await call("finish", status="done", summary="payments done" if "and refunds" in p else "all done")
        return "done"

    replies_from_child = []
    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "payments")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "all done"
    assert replies[0].startswith("Delegated scope 'payments'")
    assert replies[1].startswith("ERROR: another manager already uses the scope name 'payments'")
    assert replies_from_child[0].startswith("ERROR: another manager already uses the scope name 'main'")


def test_registry_written_read_only(department: Path):
    make_runtime(department, {})
    path = department / ".vdept" / "registry.json"
    assert set(json.loads(path.read_text())["agents"]) == {"manager", "reviewer", "worker"}
    assert path.stat().st_mode & 0o222 == 0


async def test_full_flow_over_nats(department, remotes, nats_url):
    backend = await nats_backend(nats_url, Names("demo"))
    log: list[str] = []
    rt, harness = make_runtime(department, {"manager": manager_script(log), "worker": worker}, backend=backend)
    try:
        async with running(rt):
            req = await send_request(rt.backend.bus, rt.names, "manager", "Add a hello file")
            seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
            await wait_closed(rt, f"{req}/main/manager")
        assert is_final(seen[-1]), [e.type for e in seen]
        assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
        assert [a for a, _ in harness.calls] == ["manager", "worker", "manager", "worker", "manager"]
    finally:
        await backend.close()


async def test_manager_does_small_work_itself(department, remotes):
    """Delegation is optional: a manager can change the code on the team branch, check and merge it."""
    log: list[str] = []

    async def manager(request, call):
        assert "Repos, checked out on the team branch" in request.prompt
        log.append(await call("update_plan", markdown="## Success criteria\n\n- [ ] run backend: grep -q fixed NOTES.md\n"))
        (request.cwd / "repos" / "backend" / "NOTES.md").write_text("fixed\n")  # left uncommitted on purpose
        log.append(await call("check_criteria"))
        log.append(await call("merge", repo="backend"))
        log.append(await call("finish", status="done", summary="fixed it myself"))
        return "done"

    async def worker(request, call):
        raise AssertionError("no worker is needed for this")

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Add a notes file")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
        await wait_closed(rt, f"{req}/main/manager")
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "fixed it myself", log
    assert log[1].startswith("All criteria met."), log[1]
    assert "Merged" in log[2], log[2]
    assert read_remote_file(remotes / "backend.git", "main", "NOTES.md") == "fixed\n"
    assert read_remote_file(remotes / "backend.git", f"{req}/main", "NOTES.md") == "fixed\n"
    assert [a for a, _ in harness.calls] == ["manager"]


async def test_manager_picks_up_workers_pushes_on_its_next_turn(department, remotes):
    """The manager's repos follow the team branch, so a worker's push is there on the next turn."""
    seen_on_branch = []

    async def manager(request, call):
        p = request.prompt
        backend = request.cwd / "repos" / "backend"
        if "A person sent a new request" in p:
            await call("assign_task", role="worker", task="Write data.txt", repos=["backend"])
            return "assigned"
        seen_on_branch.append((backend / "data.txt").exists())
        (backend / "data.txt").write_text((backend / "data.txt").read_text() + "edited by the manager\n")
        await call("update_plan", markdown="## Success criteria\n\n- [ ] run backend: grep -q manager data.txt\n")
        await call("merge", repo="backend")
        await call("finish", status="done", summary="worker and manager both changed it")
        return "done"

    async def worker(request, call):
        (request.cwd / "repos" / "backend" / "data.txt").write_text("from the worker\n")
        return await call("finish_task", status="done", summary="wrote data.txt")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert is_final(seen[-1]), seen[-1].payload
    assert seen_on_branch == [True]
    assert read_remote_file(remotes / "backend.git", "main", "data.txt") == "from the worker\nedited by the manager\n"
