"""Whole-department flows with scripted agents in place of the model."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

import pytest
import yaml
from conftest import make_backend, make_runtime, read_remote_file

from vdept.channels.terminal import is_final, outbox, send_request
from vdept.department.config import load_agent
from vdept.harness.base import HarnessRequest
from vdept.messages.envelope import Event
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


async def wait_closed(rt, agent_id: str) -> None:
    """The manager reports before it is marked done (after a crash in between it reports again, rather than never)."""
    for _ in range(100):
        agent = await rt.records.get_agent(agent_id)
        if agent and agent.status == "done":
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{agent_id} never closed")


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
            log.append(await call("assign_task", role="worker", task="Add hello.txt", repos=["backend"], name="hello"))
            return "planned"
        if "reports done" in p and ", hello)" in p.split("\n")[0]:
            log.append(await call("assign_task", role="worker", task="Review hello.txt on main", repos=["backend"], name="review"))
            return "sent to review"
        if "reports done" in p and ", review)" in p.split("\n")[0]:
            log.append(await call("update_plan", markdown=PLAN.format(dev="done", rev="done", tick="x")))
            log.append(await call("finish", status="done", summary="hello.txt is on main"))
            return "finished"
        raise AssertionError(f"unexpected prompt: {p[:200]}")

    return script


async def worker(request, call):
    """One general worker: the task says whether to build or to review."""
    hello = request.cwd / "repos" / "backend" / "hello.txt"
    if "Review hello.txt" in request.prompt:
        assert hello.exists(), "each worker starts from the latest main"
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
        req = await send_request(rt.backend, rt.names, "manager", "Add a hello file")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    for name in ("manager", "worker"):
        assert load_agent(department / "agents" / f"{name}.md").prompt.strip() in given[name].system_prompt
        assert given[name].skills == rt.skills_dir / name


async def test_request_planned_built_merged_reviewed(department, remotes):
    log: list[str] = []
    rt, harness = make_runtime(department, {"manager": manager_script(log), "worker": worker})
    harness.answers = lambda question: {"problems": [], "suggestions": []}  # the code review passes (R50)
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "Add a hello file")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
        await wait_closed(rt, seen[-1].reply_to)

    final = seen[-1]
    assert is_final(final), [e.type for e in seen]
    assert final.payload["summary"] == "hello.txt is on main"
    assert log[1].startswith("Not all criteria are met"), log[1]
    assert "[FAIL] run backend: test -f hello.txt" in log[1] and "[FAIL] hello.txt is approved" in log[1], log[1]
    assert log[2].startswith("ERROR: You cannot finish as done"), log[2]

    # The code is on main, a branch exists only where work happened, and the plan is in the context repo.
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
    [hello, _] = await rt.records.team(final.reply_to)
    assert hello.agent.branch.startswith(f"{req}/hello-")
    assert read_remote_file(remotes / "backend.git", hello.agent.branch, "hello.txt") == "hello\n"
    assert read_remote_file(remotes / "backend.git", f"{req}/main", "README.md") is None
    assert read_remote_file(remotes / "shared.git", hello.agent.branch, "README.md") is None
    plan = read_remote_file(remotes / "context.git", "main", f"{req}/main/plan.md")
    assert plan is not None and "- [x] review" in plan

    agents = [a for a, _ in harness.calls]
    assert agents == ["manager", "worker", "manager", "worker", "manager"]
    assert await rt.records.request_status(req) == "done"
    team = await rt.records.team(final.reply_to)
    assert [(m.agent.role, m.agent.name, m.is_open) for m in team] == [("worker", "hello", False), ("worker", "review", False)]
    assert [(m.task.status, m.task.result.split("\n\n")[0]) for m in team] == [("done", "added hello.txt"), ("done", "approved")]

    members = (await rt.records.overview(req)).members
    assert [(m.agent.role, m.state, len(m.runs)) for m in members] == [("manager", "done", 3), ("worker", "done", 2), ("worker", "done", 1)]
    runs = [run for m in members for run in m.runs]
    assert all((run.result, run.cost_usd, run.version) == ("done", 0.01, rt.agents[run.role].version) for run in runs)
    assert [run.task_id for run in members[0].runs] == [members[0].task.id, None, None], "only the first run is about its own task"
    assert [run.about for run in members[1].runs] == ["", "code review"], "the worker that changed a file had its change reviewed"
    assert "The code review passed (try 1 of 3)." in members[1].task.result
    assert members[1].task.result.endswith("- repos/backend: merged into main (it is not on GitHub, so it has no pull request)")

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
        req = await send_request(rt.backend, rt.names, "manager", "x")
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
        req = await send_request(rt.backend, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert len(attempts) == 1
    assert "budget" in seen[-1].payload["summary"]


@pytest.mark.parametrize("kind", ["memory", "real"])
async def test_manager_taken_over_after_its_copy_dies(department, kind, request):
    """Copy A hangs mid-turn without renewing; its lock runs out and copy B becomes that manager, resuming the session."""
    backend = await make_backend(request, kind, lock_seconds=1.0, ack_wait=1.5)
    hung = asyncio.Event()
    resumed = []

    async def stuck(request, call):
        await request.session.append({"project_key": "x", "session_id": request.session_id}, [{"uuid": "1", "type": "user"}])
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
        req = await send_request(backend, rt_a.names, "manager", "x")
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
        replies.append(await call("send_message", to=request.prompt.split("Your manager's agent id: ")[1].rstrip(".\n"), text="fyi"))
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
        req = await send_request(rt.backend, rt.names, "manager", "x")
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
            replies.append(await call("delegate_scope", name="payments", task="build payments"))
            return "delegated"
        if "gave you the scope `payments`" in p:
            replies.append(await call("delegate_scope", name="refunds", task="too deep"))
            await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
            await call("finish", status="done", summary="payments done")
            return "done"
        assert "manager reports done" in p and "payments done" in p
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: payments approved\n")
        await call("finish", status="done", summary="all done")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "payments")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "all done"
    assert f"Its plan is in context/{req}/payments-" in replies[0]
    assert replies[1].startswith("ERROR: that would be 3 levels")


def test_registry_written_read_only(department: Path):
    make_runtime(department, {})
    path = department / ".vdept" / "registry.json"
    assert set(json.loads(path.read_text())["agents"]) == {"manager", "worker"}
    assert path.stat().st_mode & 0o222 == 0


async def test_full_flow_over_nats_and_postgres(department, remotes, request):
    backend = await make_backend(request, "real")
    log: list[str] = []
    rt, harness = make_runtime(department, {"manager": manager_script(log), "worker": worker}, backend=backend)
    try:
        async with running(rt):
            req = await send_request(rt.backend, rt.names, "manager", "Add a hello file")
            seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
            await wait_closed(rt, seen[-1].reply_to)
        assert is_final(seen[-1]), [e.type for e in seen]
        assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
        assert [a for a, _ in harness.calls] == ["manager", "worker", "manager", "worker", "manager"]
    finally:
        await backend.close()


async def test_manager_does_small_work_itself(department, remotes):
    """Delegation is optional: a manager can change the code itself and hand it in."""
    log: list[str] = []

    async def manager(request, call):
        assert "Repos, checked out on your branch" in request.prompt
        log.append(await call("update_plan", markdown="## Success criteria\n\n- [ ] run backend: grep -q fixed NOTES.md\n"))
        (request.cwd / "repos" / "backend" / "NOTES.md").write_text("fixed\n")  # left uncommitted on purpose
        log.append(await call("open_pull_request", repo="backend", title="Add notes", summary="Adds NOTES.md"))
        log.append(await call("check_criteria"))
        log.append(await call("finish", status="done", summary="fixed it myself"))
        return "done"

    async def worker(request, call):
        raise AssertionError("no worker is needed for this")

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker})
    harness.answers = lambda question: {"problems": [], "suggestions": []}
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "Add a notes file")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
        await wait_closed(rt, seen[-1].reply_to)
    assert is_final(seen[-1]) and seen[-1].payload["summary"] == "fixed it myself", log
    assert "merged into main" in log[1] and "The code review passed" in log[1], log[1]
    assert log[2].startswith("All criteria met."), log[2]
    assert read_remote_file(remotes / "backend.git", "main", "NOTES.md") == "fixed\n"
    assert read_remote_file(remotes / "backend.git", f"{req}/main", "NOTES.md") == "fixed\n"
    assert [a for a, _ in harness.calls] == ["manager"]


async def test_manager_sees_merged_work_on_its_next_turn(department, remotes):
    """The manager's repos follow main, so a worker's change is there on the next turn."""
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
        await call("open_pull_request", repo="backend", title="Edit data", summary="One more line")
        await call("finish", status="done", summary="worker and manager both changed it")
        return "done"

    async def worker(request, call):
        (request.cwd / "repos" / "backend" / "data.txt").write_text("from the worker\n")
        return await call("finish_task", status="done", summary="wrote data.txt")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert is_final(seen[-1]), seen[-1].payload
    assert seen_on_branch == [True]
    assert read_remote_file(remotes / "backend.git", "main", "data.txt") == "from the worker\nedited by the manager\n"
