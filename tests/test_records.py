"""The central record and the lock on each agent (R48): the same behavior in memory and from Postgres."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from vdept.messages.naming import session_id
from vdept.records.base import GITHUB, LISTENING, MAIN, PERSON, Agent, LockLost, Message, Pull, Run, Stop, Task, TooManyOpen, which_limit
from vdept.records.memory import MemoryRecords
from vdept.records.postgres import RecordsUnavailable, open_records
from vdept.records.sessions import AgentSession

BOSS = Agent(id="manager-1", request_id="req-1", role="manager", branch="req-1/main")


def worker(number: int = 1) -> Agent:
    return Agent(id=f"worker-{number}", request_id="req-1", role="worker", branch="req-1/main", manager_id=BOSS.id, name="api")


@pytest.fixture(params=["memory", "postgres"])
async def records(request):
    r = MemoryRecords(1.0) if request.param == "memory" else await open_records(request.getfixturevalue("database"), "vd_demo", 1.0)
    await r.create_request("Build it", BOSS, Task(BOSS.id, "Build it", {"channel": "cli"}, id="task-boss"))
    yield r
    await r.aclose()


def from_person(to: str = BOSS.id, text: str = "Also add refunds") -> Message:
    return Message("req-1", PERSON, to, text)


async def finish(records, lock, task: Task, status="done", **more) -> list[Task | Message]:
    return await records.report(lock, task.id, status, "ok", **{"finished": True, "agent_status": status, **more})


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
        records.add_message(from_person(), old),
        records.mark_read(old, ["msg-1"]),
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


def a_run(**more) -> Run:
    return Run("manager", "abc123", "a", BOSS.id, **more)


async def test_a_run_keeps_how_it_went_and_what_it_cost(records):
    lock, run = await records.take(BOSS.id, "a"), a_run(task_id="task-boss")
    await records.start_run(run, lock)
    [member] = (await records.overview()).members
    [going] = member.runs
    assert (going.result, going.cost_usd) == (None, None) and 0 <= going.seconds < 5 and going.started_at
    await records.end_run(run.id, "failed", 0.25, "overloaded", lock=lock)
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
    assert 0 <= member.runs[1].seconds < 1.2, "by then its lock had run out"
    assert [r.result for r in member.runs[2:]] == ([] if stops_cleanly else [None])


async def test_the_overview_has_every_agent_of_a_request(records):
    other = Agent(id="manager-2", request_id="req-2", role="manager", branch="req-2/main")
    await records.create_request("Build more", other, Task(other.id, "Build more"))
    lock = await records.take(BOSS.id, "a")
    await records.start(lock, worker(), Task("worker-1", "one"))
    everything, one = await records.overview(), await records.overview("req-1")
    assert [(r.id, r.text, r.status) for r in everything.requests] == [("req-2", "Build more", "working"), ("req-1", "Build it", "working")]
    assert {m.agent.id for m in everything.members} == {"manager-1", "manager-2", "worker-1"}
    assert [r.id for r in one.requests] == ["req-1"] and [m.agent.id for m in one.members] == ["manager-1", "worker-1"]
    assert (await records.overview("nothing")).requests == []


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
    await records.pool.execute("update requests set status = 'done', finished_at = now() - interval '8 days'")
    lately = await records.overview()
    assert (lately.requests, lately.members) == ([], [])
    assert [r.text for r in (await records.overview("req-1")).requests] == ["old"]
    await records.aclose()


async def test_a_message_is_kept_until_it_is_sent_and_read(records):
    lock, message = await records.take(BOSS.id, "a"), Message("req-1", BOSS.id, PERSON, "Which colour?", expects_reply=True)
    await records.add_message(message, lock)
    assert await records.unsent_messages() == [], "its sender is still at it"
    assert await records.unsent_messages(older_than=0) == [message]
    await records.mark_message_sent(message.id)
    await records.mark_read(lock, [message.id, "nothing"])
    assert await records.unsent_messages(older_than=0) == []
    saved = await records.get_message(message.id)
    assert (saved.text, saved.expects_reply, saved.is_sent, saved.is_read) == ("Which colour?", True, True, True)
    assert await records.get_message("nothing") is None


async def test_a_conversation_is_about_its_latest_request(records):
    assert await records.latest_request("terminal:mac:/a") is None
    for number in (2, 3):
        boss = Agent(id=f"manager-{number}", request_id=f"req-{number}", role="manager", branch=f"req-{number}/main")
        await records.create_request("x", boss, Task(boss.id, "x"), "terminal:mac:/a")
    assert await records.latest_request("terminal:mac:/a") == "req-3" and await records.latest_request("terminal:mac:/b") is None
    assert await records.conversation("req-2") == "terminal:mac:/a" and await records.conversation("req-9") is None
    assert (await records.first_manager("req-3")).id == "manager-3" and await records.first_manager("req-9") is None


async def test_a_request_whose_id_is_taken_changes_nothing(records):
    again = replace(BOSS, id="manager-again")
    assert not await records.create_request("Build it again", again, Task(again.id, "x"), "terminal:mac:/a")
    assert await records.get_agent(again.id) is None and await records.latest_request("terminal:mac:/a") is None


async def test_the_latest_request_of_a_schedule_and_where_it_goes_on(records):
    for number, id_ in enumerate(("req-tidy-2026-12-31", "req-tidy-2027-01-01", "req-tidy-up-2027-01-02")):
        boss = Agent(id=f"manager-{number}", request_id=id_, role="manager", branch=f"{id_}/main")
        assert await records.create_request("x", boss, Task(boss.id, "x"), "slack-channel:C7")
    assert await records.latest_dated("req-tidy") == "req-tidy-2027-01-01" and await records.latest_dated("req-ti") is None
    await records.set_conversation("req-tidy-2027-01-01", "slack:T1:C7:9.9")
    assert await records.latest_request("slack:T1:C7:9.9") == "req-tidy-2027-01-01"


async def test_a_message_to_a_finished_manager_is_its_next_task_and_opens_the_request_again(records):
    lock = await records.take(BOSS.id, "a")
    first, second = from_person(text="first"), from_person()
    assert await records.add_message(first) == first, "it is still at work, so this is mail"
    await records.begin(lock, "task-boss")
    await finish(records, lock, await records.get_task("task-boss"), agent_status="working", read=first.id)
    assert await records.close(lock) is None
    await records.release(lock)
    assert await records.request_status("req-1") == "done"
    task = await records.add_message(second)
    assert (task.agent_id, task.instructions, task.details["from"]) == (BOSS.id, "Also add refunds", PERSON)
    assert await records.latest_task(BOSS.id) == task and not task.is_finished
    assert (await records.request_status("req-1"), (await records.get_agent(BOSS.id)).status) == ("working", "waiting")
    assert await records.unfinished("manager") == [BOSS.id]
    assert [t.id for t in await records.unsent(older_than=0)] == ["task-boss", task.id]
    assert (await records.get_message(second.id)).is_read, "its text is in the task now"


async def test_a_message_that_comes_while_the_manager_finishes_is_its_next_task(records):
    lock = await records.take(BOSS.id, "a")
    await records.begin(lock, "task-boss")
    assert await finish(records, lock, await records.get_task("task-boss"), agent_status="working") == []
    message = from_person()
    assert await records.add_message(message) == message, "it has not closed yet"
    task = await records.close(lock)
    assert task.instructions == message.text and await records.latest_task(BOSS.id) == task
    assert (await records.request_status("req-1"), (await records.get_agent(BOSS.id)).status) == ("working", "waiting")
    await finish(records, lock, task, agent_status="working")
    assert await records.close(lock) is None and await records.request_status("req-1") == "done"


async def test_many_messages_and_an_ending_at_once_lose_nothing(records):
    """Whichever comes first, one of them is the next task, and the others are mail for it."""
    lock = await records.take(BOSS.id, "a")
    await finish(records, lock, await records.get_task("task-boss"), agent_status="working")
    messages = [from_person(text=str(n)) for n in range(8)]
    await asyncio.gather(records.close(lock), *(records.add_message(m) for m in messages))
    task = await records.latest_task(BOSS.id)
    assert await records.request_status("req-1") == "working" and not task.is_finished
    assert [m.text for m in messages if (await records.get_message(m.id)).is_read] == [task.instructions]


async def closed_request(records) -> None:
    """The worker did two tasks in two repos, and then the manager finished."""
    lock = await records.take(BOSS.id, "a")
    for repo in ("backend", "frontend"):
        task = Task("worker-1", "Build it", {"repos": [repo]})
        await records.start(lock, worker(), task)
        at_work = await records.take("worker-1", "b")
        await finish(records, at_work, task)
        await records.release(at_work)
    await finish(records, lock, await records.get_task("task-boss"), agent_status="working")
    await records.close(lock)
    await records.release(lock)


async def test_a_finished_worker_goes_on_in_its_repos_and_the_request_ends_with_it(records):
    await closed_request(records)
    task = await records.add_message(replace(from_person("worker-1", "Why Postgres?"), expects_reply=True))
    assert task.details == {"from": PERSON, "answer_to": PERSON, "repos": ["backend", "frontend"], "files": []}
    assert await records.request_status("req-1") == "working"
    lock = await records.take("worker-1", "b")
    await records.begin(lock, task.id)
    answer = Message("req-1", "worker-1", PERSON, "Because")
    assert await finish(records, lock, task, tell=[answer]) == [answer]
    assert await records.request_status("req-1") == "done", "nobody is at work any more"


async def test_a_result_can_wake_the_manager_and_then_the_request_stays_open(records):
    await closed_request(records)
    task = await records.add_message(from_person("worker-1"))
    lock = await records.take("worker-1", "b")
    [next_task] = await finish(records, lock, task, tell=[Message("req-1", "worker-1", BOSS.id, "Please merge")])
    assert (next_task.agent_id, next_task.instructions, next_task.details["from"]) == (BOSS.id, "Please merge", "worker-1")
    assert await records.request_status("req-1") == "working" and await records.unfinished("manager") == [BOSS.id]


async def test_mail_that_a_worker_got_too_late_is_its_next_task(records):
    boss, task = await records.take(BOSS.id, "a"), Task("worker-1", "one")
    await records.start(boss, worker(), task)
    lock, message = await records.take("worker-1", "b"), from_person("worker-1", "Use blue")
    assert await records.add_message(message) == message
    [next_task] = await finish(records, lock, task)
    assert next_task.instructions == "Use blue" and (await records.get_agent("worker-1")).status == "waiting"
    assert await finish(records, lock, next_task) == []


async def test_a_database_from_an_earlier_version_is_brought_up_to_date(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("x", BOSS, Task(BOSS.id, "x"))
    await records.pool.execute("drop table runs; drop table sent_files, messages; alter table requests drop column conversation")
    await records.pool.execute("comment on schema vd_demo is null")
    await records.aclose()
    records = await open_records(database, "vd_demo")
    lock = await records.take(BOSS.id, "a")
    await records.start_run(a_run(), lock)
    await records.add_message(from_person(), lock)
    assert len((await records.overview()).members[0].runs) == 1 and await records.latest_request("x") is None
    await records.aclose()


async def test_a_follow_up_waits_for_a_manager_that_is_closing(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("x", BOSS, Task(BOSS.id, "x"))
    lock = await records.take(BOSS.id, "a")
    await finish(records, lock, await records.latest_task(BOSS.id), agent_status="working")
    async with records._holding(lock) as db:  # the middle of close(), after it found no message
        following = asyncio.create_task(records.add_message(from_person()))
        await asyncio.sleep(0.3)
        assert not following.done()
        await db.execute("update agents set status = 'done'")
        await db.execute("update requests set status = 'done', finished_at = now()")
    assert (await following).agent_id == BOSS.id and await records.request_status("req-1") == "working"
    await records.aclose()


async def test_agents_that_write_to_each_other_at_once_do_not_wait_for_each_other(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("x", BOSS, Task(BOSS.id, "x"))
    boss = await records.take(BOSS.id, "a")
    await records.start(boss, worker(), Task("worker-1", "one"))
    other = await records.take("worker-1", "b")
    there, back = Message("req-1", BOSS.id, "worker-1", "x"), Message("req-1", "worker-1", BOSS.id, "x")
    await asyncio.gather(
        *(records.add_message(replace(m, id=f"{m.sender}-{n}"), lock) for n in range(40) for m, lock in ((there, boss), (back, other)))
    )
    assert len(await records.unsent_messages(older_than=0)) == 80
    await records.aclose()


async def test_connecting_does_not_wait_for_the_tables_when_nothing_changed(database):
    records = await open_records(database, "vd_demo")
    async with records.pool.acquire() as db, db.transaction():
        await db.execute("lock table requests, agents, tasks, runs, messages in access exclusive mode")
        other = await asyncio.wait_for(open_records(database, "vd_demo"), 5)
    await other.aclose()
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


async def test_a_session_is_saved_entry_by_entry_and_each_entry_once(records):
    lock = await records.take(BOSS.id, "a")
    await records.save_session(lock, MAIN, [])
    assert await records.load_session(BOSS.id, MAIN) is None and await records.session_parts(BOSS.id) == []
    await records.save_session(lock, MAIN, [{"uuid": "1", "type": "user"}, {"type": "title"}, {"uuid": "1", "type": "user"}])
    await records.save_session(lock, MAIN, [{"uuid": "1", "type": "user"}, {"uuid": "2", "type": "assistant"}, {"type": "title"}])
    await records.save_session(lock, "subagents/agent-7", [{"uuid": "1", "type": "user"}])
    assert await records.load_session(BOSS.id, MAIN) == [
        {"uuid": "1", "type": "user"},
        {"type": "title"},
        {"uuid": "2", "type": "assistant"},
        {"type": "title"},  # without a uuid, an entry is always new
    ]
    assert await records.session_parts(BOSS.id) == [MAIN, "subagents/agent-7"]
    assert await records.load_session("worker-1", MAIN) is None


async def test_a_session_comes_back_as_claude_wrote_it(records):
    lock = await records.take(BOSS.id, "a")
    odd = {"uuid": "x", "message": {"content": "a binary file: \u0000\x01 ✓ 😀", "z": 1, "a": [None, 1.5, True]}}
    await records.save_session(lock, MAIN, [odd])
    assert await records.load_session(BOSS.id, MAIN) == [odd]


async def test_a_machine_that_lost_its_lock_cannot_add_to_the_session(records):
    old = await records.take(BOSS.id, "a")
    await records.save_session(old, MAIN, [{"uuid": "1"}])
    await asyncio.sleep(1.2)  # the lock runs out, and another machine becomes the manager
    new = await records.take(BOSS.id, "b")
    with pytest.raises(LockLost):
        await records.save_session(old, MAIN, [{"uuid": "late"}])
    await records.save_session(new, MAIN, [{"uuid": "2"}])
    assert await records.load_session(BOSS.id, MAIN) == [{"uuid": "1"}, {"uuid": "2"}]


async def test_a_copy_of_work_is_replaced_by_the_next_and_goes_away_with_its_task(records):
    old = await records.take(BOSS.id, "a")
    await records.keep_unpushed(old, "task-boss", "api", b"1")
    await records.keep_unpushed(old, "task-boss", "api", b"2\x00")
    assert await records.unpushed("task-boss") == {"api": b"2\x00"} and await records.unpushed("task-2") == {}
    await asyncio.sleep(1.2)  # the lock runs out, and another machine becomes the agent
    lock = await records.take(BOSS.id, "b")
    with pytest.raises(LockLost):
        await records.keep_unpushed(old, "task-boss", "api", b"late")
    await records.report(lock, "task-boss", "working", "", finished=False, agent_status="working")
    assert await records.unpushed("task-boss") == {"api": b"2\x00"}
    await records.report(lock, "task-boss", "done", "ok", finished=True, agent_status="done")
    assert await records.unpushed("task-boss") == {}


async def test_a_run_reads_and_writes_only_its_own_agents_session(records):
    session = AgentSession(records, await records.take(BOSS.id, "a"))
    assert session.id == session_id(BOSS.id) and not await session.exists() and await session.cost_usd() == 0.0
    await session.append({"project_key": "p", "session_id": session.id}, [{"type": "api-request-route"}])
    assert not await session.exists()  # Claude Code writes this before the prompt, and cannot resume from it
    await session.append(
        {"project_key": "p", "session_id": session.id},
        [{"uuid": "1", "type": "user"}, {"type": "cost-state", "totalCostUSD": 0.4}],
    )
    await session.append({"project_key": "p", "session_id": session.id, "subpath": "subagents/agent-7"}, [{"uuid": "s"}])
    assert await session.exists() and await session.cost_usd() == 0.4
    assert await session.load({"project_key": "other", "session_id": session.id}) == [
        {"type": "api-request-route"},
        {"uuid": "1", "type": "user"},
        {"type": "cost-state", "totalCostUSD": 0.4},
    ]
    with pytest.raises(ValueError):
        await session.load({"project_key": "p", "session_id": session_id("worker-1")})


URL = "https://github.com/acme/api/pull/7"


def pull(agent_id: str = BOSS.id, **more) -> Pull:
    return Pull(URL, agent_id, "api", 7, "req-1/api", "c1", **more)


async def test_only_one_machine_looks_at_a_pull_request_and_its_news_is_told_once(records):
    lock = await records.take(BOSS.id, "a")
    await records.save_pull(pull(), lock)
    claims = await asyncio.gather(*(records.due_pulls(60) for _ in range(10)))
    assert [p for claim in claims for p in claim] == [pull()] and await records.due_pulls(60) == []
    assert await records.due_pulls(0) == [pull()]

    news = Message("req-1", GITHUB, BOSS.id, "A check fails")
    told = replace(pull(), told=["failing:c1"], failed_rounds=1)
    [sent] = await records.update_pull(told, [], [news])
    assert sent.id == news.id and await records.get_message(news.id) is not None
    late = Message("req-1", GITHUB, BOSS.id, "A check fails")
    assert await records.update_pull(told, [], [late]) == [] and await records.get_message(late.id) is None
    assert await records.pulls("req-1") == [told] and await records.pulls("req-2") == []


async def test_handing_in_again_keeps_what_was_told(records):
    lock = await records.take(BOSS.id, "a")
    await records.save_pull(pull(is_held=True), lock)
    await records.update_pull(replace(pull(), told=["failing:c1"], failed_rounds=1), [])
    await records.save_pull(replace(pull(), commit="c2"), lock)
    assert await records.pulls("req-1") == [replace(pull(), commit="c2", told=["failing:c1"], failed_rounds=1)]
    assert (await records.overview("req-1")).open_pulls == await records.pulls("req-1")


async def test_a_merged_pull_request_is_not_looked_at_again(records):
    lock = await records.take(BOSS.id, "a")
    await records.save_pull(pull(), lock)
    await records.update_pull(pull(status="merged"), [])
    assert await records.due_pulls(0) == [] and [p.status for p in await records.pulls("req-1")] == ["merged"]
    assert (await records.overview("req-1")).open_pulls == []
    await records.release(lock)
    with pytest.raises(LockLost):
        await records.save_pull(pull(), lock)


async def test_news_for_an_agent_that_had_finished_is_its_next_task(records):
    lock = await records.take(BOSS.id, "a")
    await records.save_pull(pull(), lock)
    task = await records.latest_task(BOSS.id)
    await records.begin(lock, task.id)
    await finish(records, lock, task)
    [following] = await records.update_pull(pull(status="merged"), [], [Message("req-1", GITHUB, BOSS.id, "It was merged")])
    assert isinstance(following, Task) and following.details["from"] == GITHUB
    assert await records.request_status("req-1") == "working"


async def test_the_live_page_gets_what_was_said_and_the_newest_steps(records):
    lock = await records.take(BOSS.id, "a")
    await records.add_message(Message("req-1", BOSS.id, PERSON, "Which colour?", expects_reply=True), lock)
    await records.add_message(from_person())
    said = await records.messages(["req-1"])
    assert [(m.sender, m.text, m.expects_reply) for m in said] == [(BOSS.id, "Which colour?", True), (PERSON, "Also add refunds", False)]
    assert said[0].created_at <= said[1].created_at
    assert await records.messages(["req-2"]) == []
    await records.save_session(lock, MAIN, [{"uuid": str(i), "n": i} for i in range(5)])
    await records.save_session(lock, "helper", [{"uuid": "9", "n": 9}])
    entries = await records.last_entries([BOSS.id, "worker-1"], 2)
    assert {agent: [entry["n"] for entry in last] for agent, last in entries.items()} == {BOSS.id: [3, 4]}


async def test_someone_who_only_looks_changes_nothing(database):
    with pytest.raises(RecordsUnavailable, match="no records yet"):
        await open_records(database, "vd_demo", only_look=True)
    records = await open_records(database, "vd_demo")
    await records.pool.execute("comment on schema vd_demo is 'another version'")
    looking = await open_records(database, "vd_demo", only_look=True)
    assert (await looking.overview()).requests == []
    with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
        await looking.create_request("Build it", BOSS, Task(BOSS.id, "Build it"))
    assert await records.pool.fetchval("select obj_description('vd_demo'::regnamespace)") == "another version"
    await looking.aclose()
    await records.aclose()


async def at_work(records, *tasks: Task) -> list:
    """Each task is a new worker's, and the worker's lock is held."""
    boss = await records.take(BOSS.id, "a")
    for task in tasks:
        await records.start(boss, worker(int(task.agent_id.split("-")[1])), task)
    await records.release(boss)
    return [await records.take(task.agent_id, "b") for task in tasks]


async def test_workers_leave_one_place_for_managers(records):
    tasks = [Task(f"worker-{i}", "x") for i in range(1, 9)]
    locks = await at_work(records, *tasks)
    begun = await asyncio.gather(*(records.start_task(lock, task.id, 4) for lock, task in zip(locks, tasks, strict=True)))
    at_it = [task for task in begun if task]
    assert len(at_it) == 3 and all((task.tries, task.status) == (1, "working") for task in at_it)
    late = next(i for i, task in enumerate(begun) if task is None)
    assert (await records.get_task(tasks[late].id)).tries == 0, "it only waits"

    boss = await records.take(BOSS.id, "a")
    assert await records.take_place(boss, 4)
    first = next(i for i, task in enumerate(begun) if task)
    await records.release(locks[first])
    assert await records.start_task(locks[late], tasks[late].id, 4), "a place is free again"


async def test_one_manager_always_gets_its_turn(records):
    """Workers that come back from a wait can fill every place."""
    tasks = [Task(f"worker-{i}", "x") for i in (1, 2)]
    locks = await at_work(records, *tasks)
    for lock, task in zip(locks, tasks, strict=True):
        assert await records.start_task(lock, task.id, 2)
        await records.set_place(lock, "waiting")
    for lock in locks:
        await records.set_place(lock, "task")
    await records.create_request("Another", replace(BOSS, id="manager-2", request_id="req-2"), Task("manager-2", "Another"))
    one, two = await records.take(BOSS.id, "a"), await records.take("manager-2", "a")
    assert await records.take_place(one, 2) and not await records.take_place(two, 2)
    await records.set_place(one, None)
    assert await records.take_place(two, 2)


async def test_a_task_waits_until_nobody_is_in_its_files(records):
    files = [["backend/app"], ["backend/app/orders.py"], ["backend/apps"], []]
    tasks = [Task(f"worker-{i}", "x", {"files": each}) for i, each in enumerate(files, 1)]
    locks = await at_work(records, *tasks)
    assert [bool(await records.start_task(lock, task.id, 9)) for lock, task in zip(locks, tasks, strict=True)] == [True, False, True, True]
    assert await records.files_in_use() == {"worker-1": ["backend/app"], "worker-3": ["backend/apps"]}
    await records.set_place(locks[0], "waiting")
    assert not await records.start_task(locks[1], tasks[1].id, 9), "a worker keeps its files while it waits for an answer"
    await finish(records, locks[0], tasks[0])
    await records.release(locks[0])
    assert await records.start_task(locks[1], tasks[1].id, 9)


async def test_a_worker_that_asks_does_not_keep_back_the_one_that_answers(records):
    asks = Task("worker-1", "x", {"files": ["backend"]})
    answers = Task("worker-2", "Why?", {"files": ["backend/a.py"], "answer_to": "worker-1"})
    one, two = await at_work(records, asks, answers)
    assert await records.start_task(one, asks.id, 9)
    assert not await records.start_task(two, answers.id, 9), "it did not wait for the answer, and is still in its files"
    await records.set_place(one, "waiting")
    assert await records.start_task(two, answers.id, 9)


async def test_an_agent_does_its_tasks_in_order(records):
    first, second = Task("worker-1", "first"), Task("worker-1", "second")
    lock, _ = await at_work(records, first, replace(second, agent_id="worker-1"))
    assert await records.start_task(lock, second.id, 9) is None
    assert (await records.start_task(lock, first.id, 9)).tries == 1
    assert (await records.start_task(lock, first.id, 9)).tries == 2
    await finish(records, lock, first)
    assert await records.start_task(lock, second.id, 9)


async def test_the_place_of_a_machine_that_died_is_free_when_its_lock_runs_out(records):
    tasks = [Task(f"worker-{i}", "x", {"files": ["backend"]}) for i in (1, 2)]
    dead, _ = await at_work(records, *tasks)
    assert await records.start_task(dead, tasks[0].id, 2)
    await asyncio.sleep(1.2)
    alive = await records.take("worker-2", "c")
    assert await records.start_task(alive, tasks[1].id, 2)


async def test_the_person_hears_once_about_a_limit_of_the_plan(records):
    task = Task("worker-1", "x")
    [lock] = await at_work(records, task)
    for _ in range(3):
        await records.start_task(lock, task.id, 9)
    assert await records.pause_ends_in() is None and (await records.overview()).paused_for == 0

    async def told(resets_in: float | None) -> bool:
        news = Message("req-1", "worker-1", PERSON, "paused")
        resets_at = None if resets_in is None else time.time() + resets_in
        saved = await records.pause(lock, resets_at, 60, 1800, news)
        assert saved in (news, None) and bool(await records.get_message(news.id)) == bool(saved)
        return saved is not None

    assert await told(3600) and 1700 < await records.pause_ends_in() <= 1800, "it tries again before the limit resets"
    assert (await records.get_task(task.id)).tries == 1, "restarts in a long pause use up no tries"
    assert not await told(3700) and not await told(None)
    assert not await told(-5) and 50 < await records.pause_ends_in() <= 60, "never at once, even when the reset seems over"
    assert await told(5 * 3600) and 1700 < (await records.overview()).paused_for <= 1800


async def test_a_limit_without_a_reset_time_is_told_once(records):
    [lock] = await at_work(records, Task("worker-1", "x"))
    news = [Message("req-1", "worker-1", PERSON, "paused") for _ in range(2)]
    assert [await records.pause(lock, None, 60, 1800, each) for each in news] == [news[0], None]


def test_a_limit_is_told_again_when_the_agents_worked_in_between():
    hour, now = 3600.0, 1_000_000.0
    assert which_limit(now, None, now + hour) == (True, now + hour)
    week = now + 72 * hour
    assert which_limit(now, (now - 60, week), week) == (False, week), "the agents only tried again"
    assert which_limit(now, (now - 24 * hour, week), now + hour) == (True, now + hour), "the week's limit was lifted yesterday"


async def test_a_note_adds_to_the_details_of_a_task(records):
    task = Task("worker-1", "x", {"repos": ["backend"]})
    [lock] = await at_work(records, task)
    await records.note(lock, task.id, {"started_from": {"backend": "abc"}})
    assert (await records.get_task(task.id)).details == {"repos": ["backend"], "started_from": {"backend": "abc"}}


ZONE = "America/New_York"


def a_boss(number: int) -> Agent:
    return Agent(id=f"manager-goal-{number}", request_id=f"req-goal-{number}", role="manager", branch=f"req-goal-{number}/main")


async def start_a_goal(records, number: int, seen: list[str]) -> Task | None:
    boss = a_boss(number)
    return await records.start_goal(number, boss, Task(boss.id, "", {"channel": "backlog"}), seen)


async def test_goals_keep_their_order_until_they_start(records):
    for text in ("one", "two", "three"):
        assert (await records.add_goal(text)).text == text
    assert await records.move_goal(3, 1) and await records.move_goal(1, 99) and not await records.move_goal(9, 1)
    assert [g.number for g in await records.goals()] == [3, 2, 1]
    assert await records.change_goal(2, "two, but better") and not await records.change_goal(9, "x")
    task = await start_a_goal(records, 2, [])
    assert task.instructions == "two, but better" and (await records.latest_task("manager-goal-2")).instructions == "two, but better"
    assert [(g.number, g.request_id) for g in await records.goals()] == [(2, "req-goal-2"), (3, None), (1, None)]
    assert not await records.change_goal(2, "x") and not await records.move_goal(2, 1)
    assert (await records.remove_goal(3)).request_id is None and (await records.remove_goal(2)).request_id == "req-goal-2"
    assert await records.remove_goal(2) is None
    assert [g.number for g in await records.goals()] == [1] and await records.request_status("req-goal-2") == "working"


async def test_a_goal_starts_once_however_many_machines_try(records):
    await records.add_goal("one", "slack:T1:D1:1.0")
    await records.add_goal("two")
    started = await asyncio.gather(*(start_a_goal(records, number, []) for number in (1, 1, 2, 2)))
    assert len([task for task in started if task]) == 1, "the others had not seen it"
    [at_work, waiting] = await records.goals()
    assert at_work.request_id and waiting.request_id is None
    assert await start_a_goal(records, at_work.number, [at_work.request_id]) is None
    assert await start_a_goal(records, waiting.number, []) is None
    assert await start_a_goal(records, waiting.number, [at_work.request_id])
    assert await records.latest_request("slack:T1:D1:1.0") == "req-goal-1"
    overview = await records.overview()
    assert {r.id: r.by_itself for r in overview.requests} == {"req-1": False, "req-goal-1": True, "req-goal-2": True}


async def test_a_message_adds_a_goal_once_and_a_reply_adds_to_its_text_once(records):
    first = await records.add_goal("Add refunds", "slack:T1:D1:1.0", source="msg-D1-1.0")
    assert await records.add_goal("Add refunds", "slack:T1:D1:1.0", source="msg-D1-1.0") is None
    await records.add_to_goal("slack:T1:D1:1.0", "In euros", "msg-D1-1.1")
    await records.add_to_goal("slack:T1:D1:1.0", "euros", "msg-D1-1.2")
    goal = await records.add_to_goal("slack:T1:D1:1.0", "In euros", "msg-D1-1.1")
    assert goal.text == "Add refunds\n\nIn euros\n\neuros", "not again, though something else was added since"
    assert await records.add_to_goal("slack:T1:D1:2.0", "x", "msg-D1-2.1") is None
    await start_a_goal(records, first.number, [])
    assert await records.add_to_goal("slack:T1:D1:1.0", "too late", "msg-D1-1.3") is None


async def test_what_was_spent_today_counts_a_run_without_a_cost_by_how_long_it_took(records):
    lock = await records.take(BOSS.id, "a")
    for cost, limits in (
        (0.5, {}),
        (None, {}),
        (None, {"max_usd": 5.0, "max_seconds": 0.001}),
        (None, {"max_usd": 5.0, "max_seconds": 1e9}),
    ):
        run = a_run(**limits)
        await records.start_run(run, lock)
        await asyncio.sleep(0.01)
        await records.end_run(run.id, "failed", cost, lock=lock)
    await records.start_run(a_run(max_usd=5.0, max_seconds=0.001), lock)
    assert await records.spent_today(ZONE) == pytest.approx(5.5, abs=0.001), "the one that is still going has no cost yet"
    await asyncio.sleep(0.01)  # longer than its limit
    await records.release(lock)
    assert await records.spent_today(ZONE) == pytest.approx(10.5, abs=0.001)


async def test_a_request_stops_at_the_limit_unless_the_person_asked_for_it_today(records):
    await records.add_goal("one")
    await start_a_goal(records, 1, [])
    assert await records.may_wait("req-goal-1", ZONE) and not await records.may_wait("req-1", ZONE)
    await records.add_message(Message("req-goal-1", GITHUB, "manager-goal-1", "It was merged"))
    assert await records.may_wait("req-goal-1", ZONE)
    await records.add_message(Message("req-goal-1", PERSON, "manager-goal-1", "Go on"))
    assert not await records.may_wait("req-goal-1", ZONE)


async def test_a_task_on_hold_goes_to_one_caller_and_a_second_hold_is_kept(records):
    await records.add_goal("one")
    task = await start_a_goal(records, 1, [])
    assert await records.due_tasks() == []
    await records.hold_task(task.id)
    assert await records.due_tasks(ZONE) == [], "its request stops at the limit"
    found = await asyncio.gather(*(records.due_tasks() for _ in range(3)))
    [(due, claimed)] = [item for items in found for item in items]
    assert due.id == task.id and due.instructions == "one"
    await records.hold_task(task.id)  # held again before the sender was finished
    await records.task_resent(task.id, claimed)
    await records.add_message(Message("req-goal-1", PERSON, "manager-goal-1", "Go on"))
    [(due, claimed)] = await records.due_tasks(ZONE)
    await records.task_resent(task.id, claimed)
    assert await records.due_tasks() == []
    await records.hold_task(task.id)
    lock = await records.take("manager-goal-1", "a")
    await records.begin(lock, task.id)
    assert await records.due_tasks() == [], "somebody is at it"
    await records.hold_task(task.id)
    assert await records.start_task(lock, task.id, 9)
    assert await records.due_tasks() == [], "a worker is at it"


async def test_a_notice_is_saved_once(records):
    notice = Message("req-1", BOSS.id, PERSON, "Stopped for today", id="msg-limit-2026-12-23")
    assert sorted(await asyncio.gather(*(records.add_notice(notice) for _ in range(3)))) == [False, False, True]
    assert [m.text for m in await records.messages(["req-1"])] == ["Stopped for today"]


async def test_a_database_from_before_the_backlog_gets_what_it_lacks(database):
    records = await open_records(database, "vd_demo")
    await records.create_request("x", BOSS, Task(BOSS.id, "x"))
    for change in (
        "drop table goals",
        "alter table requests drop column by_itself, drop column asked_at",
        "alter table tasks drop column resend_at",
        "alter table runs drop column max_usd, drop column max_seconds",
        "drop table files",
        "alter table requests drop column is_stopped, drop column stops, drop column resumed_by, drop column thread",
        "alter table agents drop column steps",
        "alter table messages drop column options",
        "drop table sent_files",
        "alter table runs drop constraint runs_result_check",
        "alter table runs add constraint runs_result_check check (result in ('done', 'blocked', 'failed', 'crashed'))",
        "comment on schema vd_demo is 'an older version'",
    ):
        await records.pool.execute(change)
    await records.aclose()
    records = await open_records(database, "vd_demo")
    assert await records.goals() == [] and await records.spent_today(ZONE) == 0 and not await records.may_wait("req-1", ZONE)
    lock = await records.take(BOSS.id, "a")
    run = Run("manager", "abc", "a", BOSS.id)
    await records.start_run(run, lock)
    await records.end_run(run.id, "stopped", None, lock=lock)
    assert await records.stop("req-1", ["manager"]) and await records.files("x") == [] and await records.open_threads("x") == []
    await records.aclose()


async def test_who_wrote_last_is_who_wrote_on_or_started_the_newest_thread(records):
    async def start(name: str, person: str) -> None:
        boss = replace(BOSS, id=f"boss-{name}", request_id=f"req-{name}")
        await records.create_request("x", boss, Task(boss.id, "x"), f"slack:T1:C1:{name}")
        await records.save_thread(boss.request_id, {"person": person})

    assert await records.last_writer("slack:T1:") is None
    await start("a", "U1")
    await records.add_message(Message("req-a", PERSON, "boss-a", "and this"))
    await start("b", "U2")
    assert await records.last_writer("slack:T1:") == "U2"
    await records.add_message(Message("req-a", PERSON, "boss-a", "and that"))
    assert await records.last_writer("slack:T1:") == "U1"


async def test_a_task_that_a_stop_has_ended_does_not_start(records):
    await records.start(await records.take(BOSS.id, "a"), worker(), Task("worker-1", "one", id="task-1"))
    lock = await records.take("worker-1", "b")
    await records.stop("req-1", ["manager"])
    assert await records.start_task(lock, "task-1", 4) is None
    assert (await records.get_agent("worker-1")).status == "blocked" and (await records.get_task("task-1")).tries == 0


async def test_a_late_stop_never_stops_what_goes_on_again(records):
    boss = await records.take(BOSS.id, "a")
    await records.start(boss, worker(), Task("worker-1", "one", id="task-1"))
    assert not await records.stop("req-1", ["manager"], is_late=True) and not (await records.get_task("task-1")).is_finished
    assert await records.stop("req-1", ["manager"])
    await records.start(boss, worker(2), Task("worker-2", "two", id="task-2"))  # given out just before
    assert not await records.stop("req-1", ["manager"], is_late=True) and (await records.get_task("task-2")).is_finished
    await records.add_message(from_person())
    await records.stop("req-1", ["manager"], is_late=True)
    assert await records.stopped("req-1") == Stop(False, 1, (await records.messages(["req-1"]))[0].id)


async def test_a_review_of_a_pull_request_is_on_no_request_and_counts_for_the_day(records):
    review = Run("reviewer", "abc123", "a", None, about="https://github.com/acme/api/pull/7", started_at=datetime.now(UTC))
    review.result, review.cost_usd, review.error = "failed", 1.5, "overloaded"
    await records.add_review(review)
    [found] = (await records.overview()).reviews
    assert (found.id, found.role, found.about, found.result, found.error) == (
        review.id,
        *("reviewer", review.about, "failed", "overloaded"),
    )
    assert found.cost_usd == 1.5 and 0 <= found.seconds < 5
    assert (await records.overview("req-1")).reviews == []
    assert await records.spent_today("UTC") == 1.5
    began = datetime.now(UTC) - timedelta(seconds=45)
    reading = Run("manager", "a-model", "a", None, about=LISTENING, max_usd=0.2, max_seconds=90, started_at=began, result="failed")
    await records.add_review(reading)
    assert await records.spent_today("UTC") == pytest.approx(1.6, abs=0.02), "without a known cost, by how long it took"


async def test_the_conversations_of_a_channel_come_by_who_moved_last(records):
    async def start(name: str, conversation: str) -> None:
        boss = replace(BOSS, id=f"boss-{name}", request_id=f"req-{name}")
        await records.create_request("x", boss, Task(boss.id, "x"), conversation)

    await start("a", "slack:T1:C1:1.0")
    await start("b", "slack:T1:C1:2.0")
    await start("other", "slack:T1:C2:3.0")
    await start("like", "slack:T1:C_1:4.0")
    assert await records.recent_conversations("slack:T1:C1:", 14, 5) == ["slack:T1:C1:2.0", "slack:T1:C1:1.0"]
    await records.add_message(Message("req-a", PERSON, "boss-a", "and this"))
    await start("b2", "slack:T1:C1:2.5")
    await start("a2", "slack:T1:C1:1.0")
    assert await records.recent_conversations("slack:T1:C1:", 14, 2) == ["slack:T1:C1:1.0", "slack:T1:C1:2.5"]
    assert await records.recent_conversations("slack:T1:C1:", 0, 5) == []


async def test_where_to_listen_is_kept_until_it_ends(records):
    place = "slack:T1:C1:"
    assert await records.listening(place) is None and not await records.update_listening(place, {"until": "2"})
    await records.listen(place, {"until": "1", "todo": [{"do": "start", "messages": ["1"]}]})
    await records.listen(f"{place}1.0", {"until": "1"})
    await records.listen("slack:T2:C1:", {"until": "1"})
    assert await records.all_listening("slack:T1:") == [place, f"{place}1.0"]
    assert await records.update_listening(place, {"until": "2", "todo": []})
    assert await records.listening(place) == {"until": "2", "todo": []}
    await records.stop_listening(place)
    assert await records.listening(place) is None and not await records.update_listening(place, {"until": "3"})
    assert await records.all_listening("slack:T1:") == [f"{place}1.0"]
