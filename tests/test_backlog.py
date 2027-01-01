"""Goals that VD works through by itself (R61), and the daily limit that stops work nobody asked for at that moment (R62)."""

from __future__ import annotations

import asyncio
import contextlib
import re
from datetime import timedelta

import pytest
import yaml
from conftest import make_backend, make_runtime
from test_crashes import fail_once
from test_flow import running
from test_pull_requests import PASS, a_manager, a_worker, until
from test_slack import connected, workspace  # noqa: F401  a fixture
from typer.testing import CliRunner

from vdept.channels.backlog import BacklogCommands, after_the_word, parse
from vdept.channels.terminal import send_reply, send_request
from vdept.cli import app
from vdept.department.validate import validate
from vdept.records.base import PERSON
from vdept.runtime import backlog as goals
from vdept.runtime.backlog import go_on, standing
from vdept.runtime.daily_limit import over_limit
from vdept.runtime.manager import OUTAGE_TRIES
from vdept.runtime.schedules import start_due

ZONE = "America/New_York"
DONE = "## Success criteria\n\n- [x] review: ok\n"
OFF = 1e9  # dollars that no test reaches


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, lock_seconds=2.0, ack_wait=3.0)
    yield b
    await b.close()


@pytest.fixture(autouse=True)
def settled_soon(monkeypatch):
    monkeypatch.setattr(goals, "SETTLED", timedelta(seconds=0.5))


def turn_on(department, usd: float = OFF, **backlog) -> None:
    file = department / "project.yaml"
    settings = {"daily_limit": {"usd": usd, "time_zone": ZONE}, "backlog": backlog}
    file.write_text(yaml.safe_dump(yaml.safe_load(file.read_text()) | settings))


@contextlib.asynccontextmanager
async def running_and_looking(rt, roles=None, looks: int = 1):
    """The agents, and next to them what `vd start-due` does, again and again, ``looks`` of them at the same time."""

    async def look() -> None:
        while True:
            await start_due(rt.project, rt.backend, rt.names)
            await go_on(rt.project, rt.backend, rt.names, rt.registry.managers())
            await asyncio.sleep(0.2)

    async with running(rt, roles):
        looking = [asyncio.create_task(look()) for _ in range(looks)]
        try:
            yield
        finally:
            for task in looking:
                task.cancel()
            await asyncio.gather(*looking, return_exceptions=True)


async def start_one(rt) -> list[str]:
    return await goals.start_next(rt.project, rt.backend, rt.names, rt.registry.managers())


def is_new(request) -> bool:
    return "A person sent a new request" in request.prompt or "the list of work" in request.prompt


async def finish(call, summary: str = "ok") -> str:
    await call("update_plan", markdown=DONE)
    return await call("finish", status="done", summary=summary)


def goal_in(prompt: str) -> str:
    return re.search(r"goal (asked|nightly|[a-f])\b", prompt)[0]


async def add(rt, *texts: str) -> None:
    for text in texts:
        await rt.records.add_goal(text)


async def statuses(rt) -> dict[str, str]:
    return {request.text: request.status for request in (await rt.records.overview()).requests}


async def told(rt) -> list[str]:
    requests = [request.id for request in (await rt.records.overview()).requests]
    return [message.text for message in await rt.records.messages(requests) if message.recipient == PERSON]


async def ask(rt, words: str) -> str:
    return await BacklogCommands(rt.backend, rt.project, rt.registry.managers()).answer(parse(words))


# --- starting goals ---


async def test_goals_run_in_order_one_at_a_time_and_once_when_three_look(department, backend):
    turn_on(department)
    order, at_work, most = [], 0, 0

    async def manager(request, call):
        nonlocal at_work, most
        at_work += 1
        most = max(most, at_work)
        order.append(goal_in(request.prompt))
        await asyncio.sleep(0.1)
        await finish(call)
        at_work -= 1

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    await add(rt, "goal a", "goal b", "goal c", "goal d")
    await ask(rt, "move 4 1")
    async with running_and_looking(rt, ["manager"], looks=3):
        await until(lambda: len(order) == 4)
        await until(lambda: is_empty(rt))
    assert order == ["goal d", "goal a", "goal b", "goal c"] and most == 1


async def is_empty(rt) -> bool:
    return not await rt.records.goals()


async def test_a_goal_that_waits_for_an_answer_makes_room_until_five_wait(department, backend):
    turn_on(department)

    async def manager(request, call):
        if is_new(request):
            await call("message_human", text="Which one?", expects_reply=True)
            return "waiting"
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    await add(rt, *(f"goal {name}" for name in "abcdef"))
    async with running_and_looking(rt, ["manager"]):

        async def five_wait() -> bool:
            now = await standing(rt.backend, rt.names, rt.registry.managers())
            return len(now.waiting_for_person) == 5 and len(await told(rt)) == 5

        await until(five_wait)
        await asyncio.sleep(1)
        assert "goal f" not in await statuses(rt)
        shown = await ask(rt, "")
        assert "Waits for you:" in shown and "asks: Which one?" in shown and "1. goal 6: goal f" in shown
        assert "No goal starts now: 5 goals wait for you" in shown

        first = (await rt.records.overview()).requests[-1]
        await send_reply(rt.backend, rt.names, rt.registry.managers(), first.id, "The first")
        await until(lambda: started(rt, "goal f"))
    assert (await statuses(rt))["goal a"] == "done"


async def started(rt, text: str) -> bool:
    return text in await statuses(rt)


async def test_a_goal_whose_pull_request_waits_for_the_person_makes_room(department, remotes, on_github, backend):
    turn_on(department)
    turns = []
    one = a_manager(turns, "a")

    async def manager(request, call):
        if "goal b" in request.prompt:
            return await finish(call, "goal b is done")
        if "the list of work" in request.prompt:
            request.prompt = request.prompt.replace("goal", "A person sent a new request", 1)
        return await one(request, call)

    rt, harness = make_runtime(department, {"manager": manager, "worker": a_worker}, backend, pulls_every=0.1)
    harness.answers = lambda question: PASS
    await add(rt, "goal a", "goal b")
    async with running_and_looking(rt):
        await until(lambda: on_github.pulls)
        await until(lambda: told_of(rt, "goal b is done"))
        assert (await statuses(rt))["goal a"] != "done"
        [pull] = on_github.pulls.values()
        assert f"merge {pull['html_url']}" in await ask(rt, "")
        on_github.merge(pull["number"])
        await until(lambda: is_empty(rt))


async def told_of(rt, text: str) -> bool:
    overview = await rt.records.overview()
    results = [member.task.result for member in overview.members]
    return any(text in said for said in [*results, *await told(rt)])


async def test_a_goal_that_was_saved_but_not_sent_is_not_started_again(department, backend, monkeypatch):
    turn_on(department)
    turns = []

    async def manager(request, call):
        turns.append(1)
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    await add(rt, "goal a")
    fail_once(monkeypatch, goals, "send_saved")
    with pytest.raises(ConnectionError):
        await start_one(rt)
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: is_empty(rt))
    assert len(turns) == 1 and len((await rt.records.overview()).requests) == 1


async def test_a_result_that_a_crash_kept_from_the_manager_does_not_make_room(department, backend, monkeypatch):
    turn_on(department)
    monkeypatch.setattr(goals, "SETTLED", timedelta(seconds=10))
    order = []

    async def manager(request, call):
        if is_new(request):
            order.append(goal_in(request.prompt))
            if "goal a" in request.prompt:
                return await call("assign_task", role="worker", task="Build it")
        else:
            order.append("report")
        return await finish(call)

    async def worker(request, call):
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    fail_once(monkeypatch, rt, "report_back")  # the message about the task comes back after 3 seconds
    await add(rt, "goal a", "goal b")
    async with running_and_looking(rt):
        await until(lambda: is_empty(rt))
    assert order == ["goal a", "report", "goal b"]


async def test_a_restart_in_the_middle_goes_on_with_the_same_goal(department, backend):
    turn_on(department)
    order, first = [], asyncio.Event()

    async def hangs(request, call):
        first.set()
        await asyncio.Event().wait()

    async def manager(request, call):
        order.append(goal_in(request.prompt))
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": hangs}, backend)
    await add(rt, "goal a", "goal b")
    async with running_and_looking(rt, ["manager"]):
        await asyncio.wait_for(first.wait(), 30)
    rt, _ = make_runtime(department, {"manager": manager}, backend)
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: is_empty(rt))
    assert order == ["goal a", "goal b"]


async def test_without_the_setting_nothing_starts(department):
    rt, _ = make_runtime(department, {})
    await add(rt, "goal a")
    await start_one(rt)
    assert await statuses(rt) == {}
    assert "The backlog is off" in await ask(rt, "") and "The backlog is off" in await ask(rt, "add goal b")
    turn_on(department)
    rt, _ = make_runtime(department, {}, rt.backend)
    await start_one(rt)
    assert list(await statuses(rt)) == ["goal a"]


async def test_the_agent_knows_that_nobody_is_watching(department):
    turn_on(department)
    prompts = {}

    async def manager(request, call):
        prompts[goal_in(request.prompt)] = request.prompt
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": manager})
    await add(rt, "goal a")
    async with running_and_looking(rt, ["manager"]):
        await send_request(rt.backend, rt.names, "manager", "goal asked")
        await until(lambda: len(prompts) == 2)
    assert "nobody is watching" in prompts["goal a"] and "nobody is watching" not in prompts["goal asked"]


# --- the daily limit ---


async def test_at_the_limit_a_worker_and_then_a_manager_wait(department, backend):
    turn_on(department)
    runs = []

    async def manager(request, call):
        if "goal asked" in request.prompt:
            return await finish(call)
        runs.append("manager")
        if is_new(request):
            reach_limit(len(runs) == 1)
            return await call("assign_task", role="worker", task="Build it")
        return await finish(call)

    async def worker(request, call):
        runs.append("worker")
        reach_limit(len(runs) == 2)
        return await call("finish_task", status="done", summary="built")

    def reach_limit(now: bool) -> None:
        rt.project.daily_limit.usd = 0.005 if now else OFF  # what one run costs is more

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running_and_looking(rt):
        await send_request(rt.backend, rt.names, "manager", "goal asked")
        await until(lambda: rt.records.spent_today(ZONE))
        await add(rt, "goal a", "goal b")
        for so_far in (["manager"], ["manager", "worker"]):
            await until(lambda: runs == so_far)  # noqa: B023
            await asyncio.sleep(1.5)
            assert runs == so_far
            assert "No goal starts now: today's limit is reached" in await ask(rt, "")
            reach_limit(False)
        await until(lambda: is_empty(rt))
    assert runs == ["manager", "worker", "manager"] * 2


async def test_at_the_limit_what_the_person_asks_for_and_what_they_wrote_to_today_goes_on(department, backend):
    turn_on(department, usd=0.005)
    turns = []

    async def manager(request, call):
        turns.append(goal_in(request.prompt))
        if is_new(request) and "goal a" in request.prompt:
            return await call("message_human", text="Which one?", expects_reply=True)
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    goal = await rt.records.add_goal("goal a", "slack:T1:D1:1.0")
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: over_limit(rt.project, rt.records))
        await send_request(rt.backend, rt.names, "manager", "goal asked")
        await until(lambda: "goal asked" in turns)
        [goal] = await rt.records.goals()
        await until(lambda: told_of(rt, "Today's limit is reached"))
        assert turns == ["goal a", "goal asked"]
        await send_reply(rt.backend, rt.names, rt.registry.managers(), goal.request_id, "The first")
        await until(lambda: is_empty(rt))
        await asyncio.sleep(0.5)
    notices = [text for text in await told(rt) if "limit" in text]
    assert len(notices) == 1 and "of $0.01" in notices[0] and ZONE in notices[0]


async def test_a_schedule_that_is_due_at_the_limit_waits_and_is_not_forgotten(department, backend):
    nightly = {"name": "night", "at": "00:00", "time_zone": ZONE, "target": "manager", "request": "goal nightly"}
    turn_on(department)
    file = department / "project.yaml"
    file.write_text(yaml.safe_dump(yaml.safe_load(file.read_text()) | {"schedules": [nightly]}))
    turns = []

    async def manager(request, call):
        turns.append(goal_in(request.prompt))
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    rt.spent, rt.spent_at = OFF, float("inf")  # as if today had cost that
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: started(rt, "goal nightly"))
        await asyncio.sleep(1)
        assert turns == []
        rt.spent_at = float("-inf")
        await until(lambda: turns)


# --- what the person hears ---


async def test_while_claude_cannot_be_reached_one_goal_waits_and_goes_on_afterwards(department, backend):
    turn_on(department)
    is_down, attempts = True, []

    async def manager(request, call):
        attempts.append(goal_in(request.prompt))
        if is_down:
            raise RuntimeError("API Error: Request timed out.")
        return await finish(call)

    rt, _ = make_runtime(department, {"manager": manager}, backend, outage_delay=0.3)
    await add(rt, "goal a", "goal b")
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: len(attempts) == 6)
        assert set(attempts) == {"goal a"} and list(await statuses(rt)) == ["goal a"]
        is_down = False
        await until(lambda: is_empty(rt))
    assert [("cannot go on right now" in text) for text in await told(rt)] == [True], "told once"


async def test_a_goal_that_never_succeeds_is_blocked_in_the_end_and_the_next_one_starts(department):
    turn_on(department)
    attempts = []

    async def manager(request, call):
        if "goal b" in request.prompt:
            return await finish(call)
        attempts.append(1)
        raise RuntimeError("something is broken")

    rt, _ = make_runtime(department, {"manager": manager}, outage_delay=0.01)
    await add(rt, "goal a", "goal b")
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: started(rt, "goal b"))
    assert len(attempts) == 4 + OUTAGE_TRIES and "blocked: Manager turn failed" in await ask(rt, "")


async def test_work_that_stops_without_a_result_is_not_forgotten(department, backend, monkeypatch):
    monkeypatch.setattr(goals, "AT_REST", timedelta(seconds=0.5))
    turn_on(department)

    async def manager(request, call):
        if "Go on" in request.prompt:
            return await finish(call)
        return await call("message_human", text="I have looked at it")

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    await add(rt, "goal a")
    async with running_and_looking(rt, ["manager"]):
        await until(lambda: told_of(rt, "This work stopped"))
        await asyncio.sleep(1.5)
        assert [text.partition(" without")[0] for text in await told(rt)] == ["I have looked at it", "This work stopped"], (
            "once, not each time VD looks"
        )
        [goal] = await rt.records.goals()
        await send_reply(rt.backend, rt.names, rt.registry.managers(), goal.request_id, "Go on")
        await until(lambda: is_empty(rt))


async def shows(rt, text: str) -> bool:
    return text in await ask(rt, "")


async def test_a_question_answered_through_the_manager_does_not_hide_that_work_stopped(department, monkeypatch):
    monkeypatch.setattr(goals, "AT_REST", timedelta(seconds=0.5))
    turn_on(department)

    async def manager(request, call):
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it")
        return "I have read it"

    async def worker(request, call):
        await call("message_human", text="Which one?", expects_reply=True)
        return await call("finish_task", status="blocked", summary="I need an answer")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    await add(rt, "goal a")
    async with running_and_looking(rt):
        await until(lambda: shows(rt, "asks: Which one?"))
        await asyncio.sleep(1)
        assert await told(rt) == ["Which one?"]
        [goal] = await rt.records.goals()
        await send_reply(rt.backend, rt.names, rt.registry.managers(), goal.request_id, "The first")
        await until(lambda: told_of(rt, "found no next step"))
        assert "Which one?" not in await ask(rt, "")


@pytest.mark.parametrize("says_so", [True, False])
async def test_a_pull_request_that_nobody_mentioned_is_named_once(department, remotes, on_github, monkeypatch, says_so):
    monkeypatch.setattr(goals, "AT_REST", timedelta(seconds=0.5))
    turn_on(department)

    async def manager(request, call):
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        if says_so:
            [url] = [pull["html_url"] for pull in on_github.pulls.values()]
            await call("message_human", text=f"Please merge {url}")
        return "waiting"

    rt, harness = make_runtime(department, {"manager": manager, "worker": a_worker}, pulls_every=0.1)
    harness.answers = lambda question: PASS
    await add(rt, "goal a")
    async with running_and_looking(rt):
        await until(lambda: told(rt))
        await asyncio.sleep(1.5)
    [pull] = on_github.pulls.values()
    assert await told(rt) == [f"Please merge {pull['html_url']}" if says_so else f"Waiting for you to merge:\n- {pull['html_url']}"]


# --- the commands ---


@pytest.mark.parametrize(
    "text, expected",
    [
        ("backlog", ("list", ())),
        ("Backlog list", ("list", ())),
        ("`backlog move 12 1`", ("move", ("12", "1"))),
        ("backlog move goal 12 to 1", ("move", ("12", "1"))),
        ("backlog add Add refunds\nin euros", ("add", ("Add refunds\nin euros",))),
        ("backlog add: Add refunds", ("add", ("Add refunds",))),
        ("backlog: Add refunds", ("add", ("Add refunds",))),
        ("backlog: add refunds", ("add", ("add refunds",))),
        ("backlog: remove the old page", ("add", ("remove the old page",))),
        ("backlog change #12 Refunds in euros", ("change", ("12", "Refunds in euros"))),
        ("backlog remove 12", ("remove", ("12",))),
    ],
)
def test_the_commands_in_words(text, expected):
    command = parse(after_the_word(text))
    assert (command.name, command.args) == expected


@pytest.mark.parametrize("text", ["backlog grooming is needed", "backlog remove", "backlog move 12", "backlog add"])
def test_what_is_not_a_command(text):
    assert parse(after_the_word(text)) is None


@pytest.mark.parametrize("text", ["Clean up the backlog", "backlogs are long", "backlog-page is broken"])
def test_a_message_that_only_mentions_it_is_an_ordinary_one(text):
    assert after_the_word(text) is None


async def test_the_answers_say_what_happened(department):
    turn_on(department)
    rt, _ = make_runtime(department, {})
    assert "The backlog is empty" in await ask(rt, "")
    assert await ask(rt, "add goal a") == "Added as goal 1, the next one."
    assert await ask(rt, "add goal b") == "Added as goal 2, number 2 in line. To make it the next one: `backlog move 2 1`."
    assert "Goal 2 is moved." in (moved := await ask(rt, "move 2 1")) and moved.index("goal b") < moved.index("goal a")
    assert await ask(rt, "change 1 goal c") == "Goal 1 is changed." and "goal 1: goal c" in await ask(rt, "")
    await start_one(rt)
    assert "At work:\n- goal 2: goal b (`req-" in (shown := await ask(rt, "")) and "No goal starts now: 1 of 1 at work." in shown
    assert "has started cannot be changed" in await ask(rt, "change 2 x")
    assert "Its work goes on as `req-" in await ask(rt, "remove 2")
    assert await ask(rt, "remove 1") == "Goal 1 is removed: goal c"
    assert "No goal 1 is waiting" in await ask(rt, "remove 1")
    assert "You can write:" in await ask(rt, "grooming")


async def test_a_goal_has_a_thread_in_slack_from_the_message_that_added_it(department, workspace, backend):  # noqa: F811
    turn_on(department)
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        return await finish(call, f"{goal_in(request.prompt)} is done")

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    async with connected(rt):
        for _ in range(2):  # Slack sends it again
            await workspace.say("backlog: goal a &amp; more", "1.0")
            await workspace.say("In euros", "1.1", thread="1.0")
        await workspace.say("backlog add goal b", "1.2", thread="1.0")  # it gets a thread of its own
        assert workspace.texts("1.0")[:2] == ["Added as goal 1, the next one.", "Added to goal 1."]
        assert "number 2 in line." in workspace.texts("1.0")[-1]
        assert [goal.text for goal in await rt.records.goals()] == ["goal a & more\n\nIn euros", "goal b"]
        assert await statuses(rt) == {}, "nothing started"
        async with running_and_looking(rt, ["manager"]):
            await workspace.until(lambda: any("goal b is done" in str(post) for post in workspace.posts))
        assert "goal a is done" in workspace.texts("1.0") and "In euros" in prompts[0]
        assert workspace.checklists("1.0") == ["*Done* in demo"], "the person asked for it here, so they can follow it here (R67)"
        [opening] = [post for post in workspace.posts if "thread_ts" not in post]
        assert opening["markdown_text"].startswith("**goal b**\nThis started by itself")
        assert "goal b is done" in workspace.texts(opening["ts"])


async def test_in_slack_what_is_written_about_the_backlog_starts_nothing(department, workspace):  # noqa: F811
    turn_on(department)
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("backlog", "1.0")
        assert "The backlog is empty" in workspace.texts("1.0")[0]
        await workspace.say("Backlog grooming", "2.0")
        assert "You can write:" in workspace.texts("2.0")[0]
        workspace.earlier = [{"ts": "1.0", "user": "U1", "text": "backlog"}]
        await workspace.say("and add refunds", "1.1", thread="1.0")
        assert "nothing started" in workspace.texts("1.0")[1] and "backlog add <goal>" in workspace.texts("1.0")[1]
        await workspace.say("backlog add goal a", "3.0", channel="C1")
        assert workspace.texts("3.0") == [], "people talking to each other"
        await workspace.say("<@UBOT> backlog add goal a", "4.0", channel="C1")
        await workspace.say("In euros", "4.1", thread="4.0", channel="C1")
        assert workspace.texts("4.0") == ["Added as goal 1, the next one.", "Added to goal 1."]
        assert await statuses(rt) == {}
        workspace.earlier = [{"ts": "5.0", "user": "U2", "text": "Backlog for this week: the login page"}]
        await workspace.say("<@UBOT> do the first one", "5.1", thread="5.0", channel="C1")
        assert len(await statuses(rt)) == 1 and workspace.checklists("5.0"), "that was written to a colleague"


async def test_in_the_thread_of_a_request_only_a_command_is_about_the_backlog(department, workspace):  # noqa: F811
    turn_on(department)
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Add payments", "1.0")
        await workspace.say("backlog add goal a", "1.1", thread="1.0")
        await workspace.say("Backlog items need a date", "1.2", thread="1.0")
    assert [goal.text for goal in await rt.records.goals()] == ["goal a"]
    assert await rt.records.get_message("msg-D1-1.1") is None
    assert (await rt.records.get_message("msg-D1-1.2")).text == "Backlog items need a date"


async def test_the_terminal_has_the_same_commands(department, nats_url, database):
    turn_on(department)

    where = ["-p", str(department), "--nats", nats_url, "--database", database]

    def vd(*args: str):
        return CliRunner().invoke(app, ["backlog", *args, *where])

    added = await asyncio.to_thread(vd, "add", "goal a")
    assert added.exit_code == 0 and "Added as goal 1, the next one." in added.output and "backlog.slack_channel" in added.output
    await asyncio.to_thread(vd, "add", "goal", "b")
    assert "Goal 2 is moved." in (await asyncio.to_thread(vd, "move", "2", "1")).output
    shown = await asyncio.to_thread(vd)
    assert "1. goal 2: goal b\n2. goal 1: goal a" in shown.output and "Spent today: $0.00" in shown.output
    started = await asyncio.to_thread(CliRunner().invoke, app, ["start-due", *where])
    assert started.exit_code == 0 and "Started req-" in started.output
    assert "At work:\n- goal 2: goal b" in (await asyncio.to_thread(vd)).output
    wrong = await asyncio.to_thread(vd, "grooming")
    assert wrong.exit_code == 1 and "`vd backlog add <goal>`" in wrong.output


@pytest.mark.parametrize(
    "settings, problem",
    [
        ({"backlog": {}}, "needs a daily_limit"),
        ({"backlog": {"target": "worker"}}, "must be a manager"),
        ({"backlog": {"target": "nobody"}}, "is not a listed agent"),
        ({"backlog": {"slack_channel": "C7"}}, "needs the slack adapter"),
        ({"backlog": {"at_once": 0}}, "at_once"),
        ({"daily_limit": {"usd": 5, "time_zone": "New York"}}, "is not a time zone"),
        ({"daily_limit": {"usd": 0, "time_zone": ZONE}}, "usd"),
    ],
)
def test_wrong_settings_are_errors(department, settings, problem):
    file = department / "project.yaml"
    file.write_text(yaml.safe_dump(yaml.safe_load(file.read_text()) | settings))
    assert problem in "\n".join(map(str, validate(department)[1]))


def test_right_settings_are_not(department):
    turn_on(department)
    assert validate(department)[1] == []
