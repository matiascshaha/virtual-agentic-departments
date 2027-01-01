"""What `vd status` prints, and what a manager sees of its agents (R36, R48)."""

from __future__ import annotations

import asyncio
import re
import subprocess
from datetime import UTC, datetime

import pytest
from conftest import make_runtime
from test_agent_ids import is_new
from test_flow import TIMEOUT, collect_until_final, running
from typer.testing import CliRunner

from vdept.channels.status import render, render_request
from vdept.channels.terminal import send_request
from vdept.cli import app
from vdept.department.config import load_agent
from vdept.messages.naming import Names
from vdept.records.base import LISTENING, Agent, LockLost, Member, Overview, Request, Run, Task
from vdept.records.describe import duration
from vdept.records.postgres import open_records
from vdept.runtime.team import describe

START = datetime(2026, 12, 18, 12, tzinfo=UTC)


def a_run(role: str, result=None, cost=None, seconds: float | None = 90.0, **more) -> Run:
    return Run(role, "abc", "a", "agent-1", started_at=START, seconds=seconds, result=result, cost_usd=cost, **more)


def a_member(agent_id: str, status: str, runs: list[Run], result: str = "", machine: str | None = "a", **more) -> Member:
    agent = Agent(agent_id, "req-1", agent_id.split("-")[0], "req-1/main", status=status, machine=machine, **more)
    return Member(agent, Task(agent_id, "Build\nthe API", status=status, result=result), status != "done", runs)


BOSS = a_member("manager-1", "working", [a_run("manager", "done", 0.5), a_run("manager", "crashed", seconds=None), a_run("manager")])
API = a_member(
    "worker-1", "done", [a_run("worker", "failed", 0.25, error="overloaded"), a_run("worker", "done", 0.1)], "Added it", name="api"
)
OVERVIEW = Overview([Request("req-1", "Build it", "working")], [BOSS, API])


def test_status_shows_each_agent_and_never_counts_an_unknown_cost_as_zero():
    lines = render(OVERVIEW).splitlines()
    assert lines[0].split() == ["AGENT", "NAME", "REQUEST", "STATE", "RUNS", "COST", "LAST"]
    assert re.split(r"  +", lines[1]) == ["manager-1", "req-1", "working", "3", "$0.50", "Build the API"]
    assert re.split(r"  +", lines[2]) == ["worker-1", "api", "req-1", "done", "2", "$0.35", "Added it"]
    assert "Cost by request: req-1 $0.85" in lines
    assert "Cost by role:    manager $0.50, worker $0.35" in lines
    [total] = [line for line in lines if line.startswith("Total")]
    assert total.startswith("Total: $0.85") and "2 runs still going or cut off" in total
    assert render(Overview([], [])) == "Nothing is open, and nothing finished in the last 7 days."


def test_status_shows_the_reviews_of_each_pull_request():
    url = "https://github.com/acme/api/pull/7"
    reviews = [a_run("reviewer", "failed", 1.0, about=url, error="overloaded"), a_run("reviewer", "done", 2.0, about=url)]
    lines = render(Overview(OVERVIEW.requests, [BOSS, API], reviews=reviews)).splitlines()
    assert re.split(r"  +", lines[3]) == ["acme/api/pull/7", "reviewer", "done", "2", "$3.00"]
    assert "Cost by request: req-1 $0.85, reviews of pull requests $3.00" in lines
    assert "acme/api/pull/7" in render(Overview([], [], reviews=reviews))


def test_status_shows_what_reading_channels_cost():
    runs = [a_run("manager", "done", 0.01, about=LISTENING), a_run("manager", "done", 0.02, about=LISTENING)]
    lines = render(Overview(OVERVIEW.requests, [BOSS, API], reviews=runs)).splitlines()
    assert "Cost by request: req-1 $0.85, reading channels $0.03" in lines
    assert re.split(r"  +", lines[3]) == ["reading a channel", "manager", "done", "2", "$0.03"]


def test_status_of_one_request_shows_every_run():
    text = render_request(Overview(OVERVIEW.requests, [BOSS, API]))
    rows = [re.split(r"  +", line) for line in text.splitlines()]
    assert text.startswith("req-1 (working): Build it\n")
    assert [row[1:] for row in rows if row[0].startswith("Dec 18")] == [
        ["1 min", "manager-1", "done", "$0.50"],
        ["?", "manager-1", "crashed", "-"],
        ["1 min", "manager-1", "working", "-"],
        ["1 min", "worker-1 (api)", "failed", "$0.25", "overloaded"],
        ["1 min", "worker-1 (api)", "done", "$0.10"],
    ]
    cut_off = a_member("worker-2", "working", [a_run("worker")], machine=None)
    text = render_request(Overview(OVERVIEW.requests, [cut_off]))
    assert "no machine" in text and "crashed" in text, "no machine has it, so that run is not going on"


def test_durations_are_short():
    assert [duration(s) for s in (4.4, 59, 61, 3599, 3660)] == ["4 s", "59 s", "1 min", "59 min", "1 h 1 min"]


def test_a_manager_sees_how_its_agents_stand():
    assert describe(API) == "- worker-1: worker, api (finished): done; 2 runs, cost $0.35"
    assert describe(API, with_result=True).endswith("\n  Last report: Added it")
    stuck = a_member("worker-2", "working", [a_run("worker", "failed", 0.1, error="overloaded")], machine=None)
    assert describe(stuck) == "- worker-2: worker (open): no machine; 1 run, cost $0.10; its last run failed: overloaded"
    busy = a_member("worker-3", "working", [a_run("worker", seconds=720)])
    assert describe(busy) == "- worker-3: worker (open): working for 12 min; 1 run, cost -"


async def test_a_manager_can_look_at_its_agents_while_they_work(department):
    at_work, looked, seen = asyncio.Event(), asyncio.Event(), []

    async def manager(request, call):
        if is_new(request):
            seen.append(await call("check_agents"))
            await call("assign_task", role="worker", task="Build it", name="api")
            await at_work.wait()
            seen.append(await call("check_agents"))
            looked.set()
            return "assigned"
        seen.append(await call("check_agents"))
        return await call("finish", status="blocked", summary="ok")

    async def worker(request, call):
        at_work.set()
        await looked.wait()
        return await call("finish_task", status="done", summary="Added it")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt, ["manager", "worker"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        async with asyncio.timeout(TIMEOUT):
            await looked.wait()
            while len(seen) < 3:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    assert request_id and seen[0] == "You have not started any agents."
    assert re.search(r"worker, api \(open\): working for \d s; 1 run, cost -$", seen[1]), seen[1]
    assert re.search(r"worker, api \(finished\): done; 1 run, cost \$0.01\n  Last report: Added it$", seen[2]), seen[2]


async def test_every_failed_try_is_kept_with_its_cost_and_reason(department):
    tries = []

    async def worker(request, call):
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError("overloaded")
        return await call("finish_task", status="blocked", summary="Which port?")

    async def manager(request, call):
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it")
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        return await call("finish", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt, ["manager", "worker"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, request_id), TIMEOUT)
    [_, member] = (await rt.records.overview(request_id)).members
    assert [(r.result, r.error, r.cost_usd) for r in member.runs] == [
        ("failed", "RuntimeError: overloaded", 0.01),
        ("failed", "RuntimeError: overloaded", 0.01),
        ("blocked", "", 0.01),
    ]
    assert len({r.task_id for r in member.runs}) == 1


async def test_a_lost_lock_stops_the_work_after_a_run_but_a_lost_connection_does_not(department, monkeypatch, caplog):
    rt, _ = make_runtime(department, {})
    boss = Agent("manager-1", "req-1", "manager", "req-1/main")
    await rt.records.create_request("x", boss, Task(boss.id, "x"))
    old = await rt.records.take(boss.id, "a")
    run = Run("manager", "abc", "a", boss.id)
    await rt.records.start_run(run, old)
    await rt.records.release(old)
    await rt.records.take(boss.id, "b")
    with pytest.raises(LockLost):
        await rt.end_run(run, "done", 0.5, lock=old)

    async def no_connection(*args, **more):
        raise OSError("connection refused")

    monkeypatch.setattr(rt.records, "end_run", no_connection)
    await rt.end_run(run, "done", 0.5, lock=old)
    assert "cost 0.5" in caplog.text and "connection refused" in caplog.text


def test_the_version_of_a_role_is_what_git_calls_its_file(department):
    path = department / "agents" / "worker.md"
    version = load_agent(path).version
    given = subprocess.run(["git", "hash-object", str(path)], capture_output=True, text=True, check=True).stdout
    assert len(version) == 12 and given.startswith(version)
    path.write_text(path.read_text() + "\nBe brief.\n")
    assert load_agent(path).version != version


def test_vd_status_reads_the_database(department, nats_url, database):
    where = ["-p", str(department), "--nats", nats_url, "--database", database]
    assert "Nothing is open" in CliRunner().invoke(app, ["status", *where]).output

    async def add() -> None:
        records = await open_records(database, Names("demo").schema)
        boss = Agent("manager-1", "req-1", "manager", "req-1/main")
        await records.create_request("Build it", boss, Task(boss.id, "Build it"))
        lock, run = await records.take(boss.id, "a"), Run("manager", "abc", "a", boss.id)
        await records.start_run(run, lock)
        await records.end_run(run.id, "done", 0.125, lock=lock)
        await records.aclose()

    asyncio.run(add())
    everything = CliRunner().invoke(app, ["status", *where])
    assert everything.exit_code == 0 and "manager-1" in everything.output and "Cost by request: req-1 $0.12" in everything.output
    one = CliRunner().invoke(app, ["status", "req-1", *where])
    assert one.exit_code == 0 and one.output.startswith("req-1 (working): Build it")
    unknown = CliRunner().invoke(app, ["status", "req-9", *where])
    assert unknown.exit_code == 1 and "no request 'req-9'" in unknown.output
