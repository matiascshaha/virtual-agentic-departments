"""Whole-department flows with scripted agents in place of the model."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

import yaml
from conftest import make_runtime, read_remote_file

from vdept.adapters.cli import is_final, outbox, send_request
from vdept.backends.memory import memory_backend
from vdept.department import start
from vdept.envelope import Event
from vdept.naming import JobKey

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
| 1 | hello.txt | developer.hello | {dev} |
| 2 | review | reviewer | {rev} |

## Success criteria

- [ ] run backend: test -f hello.txt
- [{tick}] review: reviewer approves hello.txt
"""


def manager_script(log: list[str]):
    async def script(request, call):
        p = request.prompt
        if "A person sent a new request" in p:
            log.append(await call("update_plan", markdown=PLAN.format(dev="assigned", rev="todo", tick=" ")))
            log.append(await call("check_criteria"))
            log.append(await call("finish", status="done", summary="too early"))  # refused: criteria unmet
            log.append(await call("assign_task", role="developer", task="Add hello.txt", repos=["backend"], worker="hello"))
            return "planned"
        if "developer reports done" in p:
            log.append(await call("assign_task", role="reviewer", task="Review hello.txt on the team branch", repos=["backend"]))
            return "sent to review"
        if "reviewer reports done" in p:
            log.append(await call("update_plan", markdown=PLAN.format(dev="done", rev="done", tick="x")))
            log.append(await call("merge", repo="backend"))
            log.append(await call("finish", status="done", summary="hello.txt is on main"))
            return "finished"
        raise AssertionError(f"unexpected prompt: {p[:200]}")

    return script


async def developer(request, call):
    (request.cwd / "repos" / "backend" / "hello.txt").write_text("hello\n")
    return await call("finish_task", status="done", summary="added hello.txt")


async def reviewer(request, call):
    assert (request.cwd / "repos" / "backend" / "hello.txt").exists(), "reviewer sees the team branch"
    return await call("finish_task", status="done", summary="approved")


async def test_request_planned_built_reviewed_merged(department, remotes):
    log: list[str] = []
    rt, harness = make_runtime(department, {"manager": manager_script(log), "developer": developer, "reviewer": reviewer})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Add a hello file")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
        await wait_closed(rt, f"{req}/main/manager")

    final = seen[-1]
    assert is_final(final), [e.type for e in seen]
    assert final.payload["summary"] == "hello.txt is on main"
    assert log[1].startswith("Not all criteria are met"), log[1]
    assert "[FAIL] run backend: test -f hello.txt" in log[1] and "[FAIL] reviewer approves hello.txt" in log[1], log[1]
    assert log[2].startswith("ERROR: You cannot finish as done"), log[2]
    assert "Merged" in log[-2], log[-2]

    # The code is on main, the team branch exists only where work happened, and the plan is in the context repo.
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
    assert read_remote_file(remotes / "backend.git", f"{req}/main", "hello.txt") == "hello\n"
    assert read_remote_file(remotes / "shared.git", f"{req}/main", "README.md") is None
    plan = read_remote_file(remotes / "context.git", "main", f"{req}/main/plan.md")
    assert plan is not None and "- [x] review" in plan

    agents = [a for a, _ in harness.calls]
    assert agents == ["manager", "developer", "manager", "reviewer", "manager"]
    record = await rt.get_record(f"{req}/main/manager")
    assert record.status == "closed" and record.reports == ["developer.hello", "reviewer"]

    evs = await events(rt)
    done = [(e.agent, e.type) for e in evs if e.type in ("done", "failed", "blocked")]
    assert done == [("developer", "done"), ("reviewer", "done"), ("manager", "done")]
    assert sum(e.cost_usd for e in evs) > 0


async def test_failing_worker_is_retried_then_reported_blocked(department):
    attempts = []

    async def flaky(request, call):
        attempts.append(1)
        raise RuntimeError("the model API is down")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="developer", task="anything", repos=["backend"])
            return "assigned"
        assert "developer reports blocked" in request.prompt
        assert "Failure details: tried 4 attempt(s)" in request.prompt
        await call("finish", status="blocked", summary="developer keeps failing")
        return "escalated"

    rt, _ = make_runtime(department, {"manager": manager, "developer": flaky})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert seen[-1].type == "task.blocked" and seen[-1].payload["summary"] == "developer keeps failing"
    assert len(attempts) == 4  # the first try and 3 retries (soul.md default)
    assert any(e.type == "failed" and e.agent == "developer" for e in await events(rt))


async def test_budget_errors_are_not_retried(department):
    attempts = []

    async def broke(request, call):
        attempts.append(1)
        raise RuntimeError("max budget exceeded")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="developer", task="anything")
            return "assigned"
        await call("finish", status="blocked", summary=request.prompt.split("\n")[2])
        return "escalated"

    rt, _ = make_runtime(department, {"manager": manager, "developer": broke})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert len(attempts) == 1
    assert "budget" in seen[-1].payload["summary"]


async def test_manager_job_taken_over_after_its_copy_dies(department):
    """Copy A hangs mid-turn without renewing; its lease expires and copy B takes the job, resuming the session."""
    backend = memory_backend(lease_ttl=1.0, ack_wait=1.5)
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


async def test_relationships_limit_who_may_message_whom(department):
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["relationships"] = [{"agent": "developer", "can_message": ["manager"]}]
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    replies = []

    async def dev(request, call):
        replies.append(await call("send_message", to="qa", text="please test"))
        replies.append(await call("send_message", to="human", text="hi"))
        replies.append(await call("send_message", to=request.prompt.split("Your manager's job address: ")[1].rstrip(".\n"), text="fyi"))
        return await call("finish_task", status="done", summary="ok")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="developer", task="x")
            return "assigned"
        if "Message from developer" in request.prompt:
            return "noted"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        await call("finish", status="done", summary="ok")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager, "developer": dev})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert replies[0].startswith("ERROR: you may not message qa")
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


def test_registry_written_read_only(department: Path):
    make_runtime(department, {})
    path = department / ".vdept" / "registry.json"
    assert set(json.loads(path.read_text())["agents"]) == {"manager", "system-architect", "developer", "qa", "reviewer"}
    assert path.stat().st_mode & 0o222 == 0


async def test_full_flow_over_nats(department, remotes, nats_url):
    from vdept.backends.nats import nats_backend
    from vdept.naming import Names

    backend = await nats_backend(nats_url, Names("demo"))
    log: list[str] = []
    rt, harness = make_runtime(department, {"manager": manager_script(log), "developer": developer, "reviewer": reviewer}, backend=backend)
    try:
        async with running(rt):
            req = await send_request(rt.backend.bus, rt.names, "manager", "Add a hello file")
            seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
            await wait_closed(rt, f"{req}/main/manager")
        assert is_final(seen[-1]), [e.type for e in seen]
        assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
        assert [a for a, _ in harness.calls] == ["manager", "developer", "manager", "reviewer", "manager"]
    finally:
        await backend.close()
