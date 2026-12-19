"""The central record and the lock on each agent (R48): the same behavior in memory and from Postgres."""

from __future__ import annotations

import asyncio

import asyncpg
import pytest

from vdept.records.base import Agent, LockLost, Run, Task, TooManyOpen
from vdept.records.memory import MemoryRecords
from vdept.records.postgres import RecordsUnavailable, open_records

BOSS = Agent(id="manager-1", request_id="req-1", role="manager", branch="req-1/main")


def worker(number: int = 1) -> Agent:
    return Agent(id=f"worker-{number}", request_id="req-1", role="worker", branch="req-1/main", manager_id=BOSS.id, name="api")


@pytest.fixture(params=["memory", "postgres"])
async def records(request):
    r = MemoryRecords(1.0) if request.param == "memory" else await open_records(request.getfixturevalue("database"), "vd_demo", 1.0)
    await r.create_request("Build it", BOSS, Task(BOSS.id, "Build it", {"channel": "cli"}, id="task-boss"))
    yield r
    await r.aclose()


async def finish(records, lock, task: Task, status="done", **more) -> None:
    await records.report(lock, task.id, status, "ok", **{"finished": True, "agent_status": status, **more})


async def test_a_request_is_saved_with_its_manager_and_the_managers_task(records):
    assert await records.get_agent(BOSS.id) == BOSS
    task = await records.latest_task(BOSS.id)
    assert (task.instructions, task.details, task.status, task.is_sent) == ("Build it", {"channel": "cli"}, "waiting", False)
    assert await records.request_status("req-1") == "working"
    assert await records.get_agent("nobody") is None and await records.get_task("nothing") is None
    assert await records.latest_task("nobody") is None and await records.team(BOSS.id) == []


async def test_only_one_of_many_machines_gets_the_lock(records):
    locks = await asyncio.gather(*(records.take(BOSS.id, f"machine-{i}") for i in range(20)))
    assert len([lock for lock in locks if lock]) == 1
    assert (await records.get_agent(BOSS.id)).machine is not None
    assert await records.take("nobody", "machine") is None


async def test_a_lock_lasts_while_it_is_renewed_and_then_runs_out(records):
    lock = await records.take(BOSS.id, "a")
    for _ in range(3):
        await asyncio.sleep(0.5)
        assert await records.renew(lock)
    assert await records.take(BOSS.id, "b") is None
    await asyncio.sleep(1.2)
    assert (await records.get_agent(BOSS.id)).machine is None
    assert await records.renew(lock), "nobody took it, so it is still ours"
    await asyncio.sleep(1.2)
    assert await records.take(BOSS.id, "b")


async def test_a_machine_that_lost_its_lock_can_change_nothing(records):
    old = await records.take(BOSS.id, "same-name")
    task = Task("worker-1", "Build the API")
    await records.start(old, worker(), task)
    await asyncio.sleep(1.2)
    new = await records.take(BOSS.id, "same-name")  # copies in one process share a name, so only the number tells them apart
    before = await records.get_agent(BOSS.id), await records.latest_task(BOSS.id), await records.team(BOSS.id)
    assert not await records.renew(old)
    for change in (
        records.begin(old, "task-boss"),
        records.start(old, worker(2), Task("worker-2", "x")),
        records.report(old, "task-boss", "done", "x", finished=True, agent_status="done"),
        records.close(old),
        records.set_failed_starts(old, 3),
    ):
        with pytest.raises(LockLost):
            await change
    await records.release(old)
    assert (await records.get_agent(BOSS.id), await records.latest_task(BOSS.id), await records.team(BOSS.id)) == before
    await records.begin(new, "task-boss")


async def test_a_released_lock_is_free_at_once_and_useless_to_its_old_holder(records):
    lock = await records.take(BOSS.id, "a")
    await records.release(lock)
    assert not await records.renew(lock)
    with pytest.raises(LockLost):
        await records.begin(lock, "task-boss")
    assert await records.take(BOSS.id, "b")


async def test_the_team_shows_who_still_has_work(records):
    lock = await records.take(BOSS.id, "a")
    first, second = Task("worker-1", "one"), Task("worker-1", "two")
    await records.start(lock, worker(), first)
    await records.start(lock, worker(), second)
    at_work = await records.take("worker-1", "b")
    await finish(records, at_work, first)
    [member] = await records.team(BOSS.id)
    assert member.is_open and member.agent.name == "api" and member.task.id == second.id
    await finish(records, at_work, second, "blocked")
    [member] = await records.team(BOSS.id)
    assert not member.is_open and (member.task.status, member.task.result) == ("blocked", "ok")


async def test_the_limit_counts_agents_with_open_work(records):
    lock = await records.take(BOSS.id, "a")
    task = Task("worker-1", "one")
    await records.start(lock, worker(1), task, limit=1)
    with pytest.raises(TooManyOpen):
        await records.start(lock, worker(2), Task("worker-2", "two"), limit=1)
    await records.start(lock, worker(1), Task("worker-1", "more"), limit=1)
    assert [m.agent.id for m in await records.team(BOSS.id)] == ["worker-1"]


async def test_tasks_started_at_the_same_time_stay_within_the_limit(records):
    lock = await records.take(BOSS.id, "a")
    starts = [records.start(lock, worker(i), Task(f"worker-{i}", "x"), limit=3) for i in range(10)]
    results = await asyncio.gather(*starts, return_exceptions=True)
    assert [type(r) for r in results].count(TooManyOpen) == 7 and len(await records.team(BOSS.id)) == 3


async def test_a_result_and_the_task_it_goes_on_to_are_saved_together(records):
    lock = await records.take(BOSS.id, "a")
    task, following = Task("worker-1", "build"), Task("worker-2", "test")
    await records.start(lock, worker(1), task)
    at_work = await records.take("worker-1", "b")
    await finish(records, at_work, task, details={"routed": {"task_id": following.id}}, following=(worker(2), following))
    assert (await records.get_task(task.id)).details == {"routed": {"task_id": following.id}}
    assert [(m.agent.id, m.is_open) for m in await records.team(BOSS.id)] == [("worker-1", False), ("worker-2", True)]


async def test_a_blocked_request_goes_on_and_is_done_only_when_its_manager_closes(records):
    lock, task = await records.take(BOSS.id, "a"), Task(BOSS.id, "", id="task-boss")
    await finish(records, lock, task, "blocked", finished=False, details={"failure": {"failed": "x"}})
    assert await records.request_status("req-1") == "blocked" and not (await records.get_task(task.id)).is_finished
    await records.begin(lock, task.id)
    assert await records.request_status("req-1") == "working"
    await finish(records, lock, task, agent_status="working")
    saved = await records.get_task(task.id)
    assert saved.is_finished and saved.details == {"channel": "cli"}, "the old failure is gone, the rest stays"
    assert await records.request_status("req-1") == "working"
    await records.close(lock)
    assert await records.request_status("req-1") == "done" and (await records.get_agent(BOSS.id)).status == "done"


async def test_a_worker_never_changes_the_status_of_the_request(records):
    lock, task = await records.take(BOSS.id, "a"), Task("worker-1", "x")
    await records.start(lock, worker(), task)
    await finish(records, await records.take("worker-1", "b"), task, "blocked")
    assert await records.request_status("req-1") == "working"


async def test_unsent_tasks_are_found_until_they_are_sent(records):
    assert await records.unsent() == [], "its sender may still be at it"
    assert [task.id for task in await records.unsent(older_than=0)] == ["task-boss"]
    await records.mark_sent("task-boss")
    assert await records.unsent(older_than=0) == []


async def test_unfinished_lists_what_a_machine_could_take_over(records):
    assert await records.unfinished("manager") == [BOSS.id] and await records.unfinished("worker") == []
    lock = await records.take(BOSS.id, "a")
    assert await records.unfinished("manager") == []
    await records.close(lock)
    await records.release(lock)
    assert await records.unfinished("manager") == []


def a_run(agent_id: str | None = BOSS.id, **more) -> Run:
    return Run("manager", "abc123", "a", agent_id, **more)


async def test_a_run_keeps_how_it_went_and_what_it_cost(records):
    lock, run = await records.take(BOSS.id, "a"), a_run(task_id="task-boss")
    await records.start_run(run, lock)
    [member] = (await records.overview()).members
    [going] = member.runs
    assert (going.result, going.cost_usd) == (None, None) and 0 <= going.seconds < 5 and going.started_at
    await records.end_run(run.id, "failed", 0.25, "overloaded", lock)
    second = a_run()
    await records.start_run(second, lock)
    await records.end_run(second.id, "done", None, lock=lock)
    [member] = (await records.overview("req-1")).members
    assert [(r.id, r.task_id, r.version, r.machine) for r in member.runs] == [
        (run.id, "task-boss", "abc123", "a"),
        (second.id, None, "abc123", "a"),
    ]
    assert [(r.result, r.error, r.cost_usd) for r in member.runs] == [("failed", "overloaded", 0.25), ("done", "", None)]
    assert all(r.seconds is not None for r in member.runs)


@pytest.mark.parametrize("stops_cleanly", [True, False])
async def test_a_run_that_did_not_end_has_crashed_once_the_lock_changes_hands(records, stops_cleanly):
    lock, ended, cut_off = await records.take(BOSS.id, "a"), a_run(), a_run()
    await records.start_run(ended, lock)
    await records.end_run(ended.id, "done", 0.5, lock=lock)
    await records.start_run(cut_off, lock)
    if stops_cleanly:
        await records.release(lock)
    else:
        await asyncio.sleep(1.2)
        new = await records.take(BOSS.id, "b")
        with pytest.raises(LockLost):
            await records.end_run(cut_off.id, "done", 9.0, lock=lock)
        with pytest.raises(LockLost):
            await records.start_run(a_run(), lock)
        running = a_run()
        await records.start_run(running, new)
        await records.release(lock)  # the old machine's, so it must not touch the new machine's run
    [member] = (await records.overview()).members
    assert [(r.result, r.cost_usd) for r in member.runs[:2]] == [("done", 0.5), ("crashed", None)]
    assert member.runs[1].seconds is None
    assert [r.result for r in member.runs[2:]] == ([] if stops_cleanly else [None])


async def test_the_overview_has_every_agent_of_a_request_and_the_reviews(records):
    other = Agent(id="manager-2", request_id="req-2", role="manager", branch="req-2/main")
    await records.create_request("Build more", other, Task(other.id, "Build more"))
    lock = await records.take(BOSS.id, "a")
    await records.start(lock, worker(), Task("worker-1", "one"))
    first, second, elsewhere = (a_run(None, about=about) for about in ("acme/api#1", "acme/api#1", "acme/api#2"))
    for run in (first, elsewhere, second):  # the first review of #1 was cut off
        await records.start_run(run)
    await records.end_run(second.id, "done", 0.1)
    everything, one = await records.overview(), await records.overview("req-1")
    assert [(r.id, r.text, r.status) for r in everything.requests] == [("req-2", "Build more", "working"), ("req-1", "Build it", "working")]
    assert {m.agent.id for m in everything.members} == {"manager-1", "manager-2", "worker-1"}
    assert {r.id: r.result for r in everything.reviews} == {first.id: "crashed", elsewhere.id: None, second.id: "done"}
    assert [r.id for r in one.requests] == ["req-1"] and [m.agent.id for m in one.members] == ["manager-1", "worker-1"]
    assert one.reviews == [] and (await records.overview("nothing")).requests == []


async def test_the_state_says_who_is_stuck(records):
    async def state(agent_id: str) -> str:
        return next(m.state for m in (await records.overview()).members if m.agent.id == agent_id)

    lock, task = await records.take(BOSS.id, "a"), Task("worker-1", "one")
    await records.start(lock, worker(), task)
    assert await state("worker-1") == "waiting"
    at_work = await records.take("worker-1", "b")
    await records.begin(at_work, task.id)
    assert await state("worker-1") == "working"
    await asyncio.sleep(1.2)
    assert await state("worker-1") == "no machine"
    await records.renew(at_work)
    await finish(records, at_work, task)
    assert await state("worker-1") == "done"
    await records.renew(lock)
    await records.start(lock, worker(), Task("worker-1", "two"))
    assert await state("worker-1") == "waiting", "it has new work"
    await records.set_failed_starts(lock, 2)
    assert await state(BOSS.id) == "cannot start"


async def test_the_overview_leaves_out_what_finished_long_ago(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("old", BOSS, Task(BOSS.id, "x"))
    await records.start_run(a_run(None, about="acme/api#1"))
    await records.pool.execute("update requests set status = 'done', finished_at = now() - interval '8 days'")
    await records.pool.execute("update runs set started_at = now() - interval '8 days'")
    lately = await records.overview()
    assert (lately.requests, lately.members, lately.reviews) == ([], [], [])
    assert [r.text for r in (await records.overview("req-1")).requests] == ["old"]
    await records.aclose()


async def test_a_database_from_before_the_runs_gets_the_new_table(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("x", BOSS, Task(BOSS.id, "x"))
    await records.pool.execute("drop table runs")
    await records.aclose()
    records = await open_records(database, "vd_demo")
    await records.start_run(a_run(), await records.take(BOSS.id, "a"))
    assert len((await records.overview()).members[0].runs) == 1
    await records.aclose()


async def test_machines_that_connect_at_once_create_the_tables_once_and_projects_stay_apart(database):
    opened = await asyncio.gather(*(open_records(database, name) for name in ["vd_one"] * 8 + ["vd_two-x"]))
    await opened[0].create_request("x", BOSS, Task(BOSS.id, "x"))
    assert await opened[1].get_agent(BOSS.id) == BOSS
    assert await opened[-1].get_agent(BOSS.id) is None
    await asyncio.gather(*(r.aclose() for r in opened))


async def test_every_foreign_key_has_an_index(database):
    """Without one, finding a manager's workers reads every agent there ever was."""
    records = await open_records(database, "vd_demo")
    missing = await records.pool.fetch(
        """select c.conrelid::regclass, a.attname from pg_constraint c
           join pg_attribute a on a.attrelid = c.conrelid and a.attnum = c.conkey[1]
           where c.contype = 'f' and c.connamespace = 'vd_demo'::regnamespace
             and not exists (select 1 from pg_index i where i.indrelid = c.conrelid and i.indkey[0] = a.attnum)"""
    )
    await records.aclose()
    assert missing == []


@pytest.mark.parametrize("url", ["postgresql://postgres@127.0.0.1:1/postgres", "nonsense"])
async def test_a_database_that_cannot_be_reached_is_one_clear_error(url):
    with pytest.raises(RecordsUnavailable, match="vd dev-server"):
        await open_records(url, "vd_demo")


async def test_a_user_who_may_not_create_tables_is_one_clear_error(database):
    db = await asyncpg.connect(database)
    await db.execute("create role guest login")
    try:
        with pytest.raises(RecordsUnavailable, match="Cannot create VD's tables"):
            await open_records(database.replace("postgres@", "guest@"), "vd_demo")
    finally:
        await db.execute("drop role guest")
        await db.close()


async def test_the_database_itself_refuses_an_unknown_status(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("x", BOSS, Task(BOSS.id, "x"))
    with pytest.raises(asyncpg.CheckViolationError):
        await records.pool.execute("update agents set status = 'sleeping'")
    await records.aclose()
