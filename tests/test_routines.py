"""Routines that a person sets up in a chat (R72)."""

# ruff: noqa: F811  the fixtures come from test_slack

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from conftest import make_runtime
from test_flow import running
from test_pull_requests import until
from test_slack import DONE, backend, connected, workspace  # noqa: F401  two fixtures

from vdept.channels.terminal import new_request, send_request
from vdept.records.base import Routine
from vdept.runtime.routines import DAYS, next_time, run_of, start_routines, when

NEW_YORK = "America/New_York"
WEEKDAYS = DAYS[:5]


def routine(name="check", times=("09:00",), days=(), on=None, zone=NEW_YORK, **more) -> Routine:
    return Routine(name, "Check the tests", list(times), zone, "manager", "slack-channel:D1", list(days), on, **more)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    "found, after, expected",
    [
        (routine(), "2027-01-01T13:59", "2027-01-01T14:00"),
        (routine(), "2027-01-01T14:00", "2027-01-02T14:00"),
        (routine(days=WEEKDAYS), "2027-01-01T15:00", "2027-01-04T14:00"),
        (routine(days=["fri"]), "2027-01-01T15:00", "2027-01-08T14:00"),
        (routine(times=["18:00", "09:00"]), "2027-01-01T15:00", "2027-01-01T23:00"),
        (routine(times=["23:30"]), "2027-01-02T03:00", "2027-01-02T04:30"),
        (routine(), "2027-03-13T15:00", "2027-03-14T13:00"),
        (routine(times=["02:30"]), "2027-03-14T00:00", "2027-03-14T07:30"),
        (routine(on=date(2027, 1, 5)), "2027-01-01T00:00", "2027-01-05T14:00"),
        (routine(on=date(2027, 1, 5)), "2027-01-05T14:00", None),
    ],
    ids=["today", "tomorrow", "over-the-weekend", "next-week", "later-today", "still-the-day-before", "clock-goes-forward",
         "an-hour-that-does-not-exist", "once", "once-and-past"],
)  # fmt: skip
def test_when_a_routine_runs_next(found, after, expected):
    assert next_time(found, at(after)) == (expected and at(expected))


def test_its_times_in_words():
    assert when(routine()) == "every day at 09:00 (America/New_York)"
    assert when(routine(days=WEEKDAYS, times=["17:30", "09:00"])) == "every weekday at 09:00 and 17:30 (America/New_York)"
    assert when(routine(days=["mon", "wed", "fri"], zone="UTC")) == "every Monday, Wednesday and Friday at 09:00 (UTC)"
    assert when(routine(on=date(2027, 1, 5), zone="UTC")) == "once, on Tuesday, January 5, at 09:00 (UTC)"


def test_the_request_of_a_run_names_its_routine():
    assert run_of("req-check-tests-2027-01-05-0900") == "check-tests"
    assert run_of("req-maintenance-2027-01-05") is None and run_of("req-1234567890") is None


async def due(records, name: str, ago: timedelta = timedelta(minutes=1)) -> None:
    """Make its next time a moment ago."""
    [found] = [found for found in await records.routines() if found.name == name]
    found.next_at = datetime.now(UTC) - ago
    found.on = found.on and date(2020, 1, 5)
    await records.save_routine(found)


async def test_a_person_sets_one_up_gets_its_results_and_stops_it(department, workspace, backend):
    async def manager(request, call):
        await call("update_plan", markdown=DONE)
        prompt = request.prompt
        if "one run of a routine" in prompt:
            assert "Check the tests of the shop" in prompt
            return await call("finish", status="done", summary="All tests pass.")
        if "Stop" in prompt:
            assert "`check-tests`, every weekday at 09:00" in prompt, "it sees what there is"
            text = await call("remove_routine", name="check-tests")
        else:
            text = await call(
                "set_routine",
                name="Check tests!",
                request="Check the tests of the shop",
                times=["9:00"],
                days=["fri", "mon", "tue", "wed", "thu"],
            )
        return await call("finish", status="done", summary=text)

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("<@UBOT> Every weekday at 9, check the tests", "1.0", channel="C1")
        await workspace.until(
            lambda: any("Saved as `check-tests`: every weekday at 09:00 (America/New_York)" in t for t in workspace.texts("1.0"))
        )
        [saved] = await backend.records.routines()
        assert saved.next_at > datetime.now(UTC) and saved.conversation == "slack-channel:C1"
        await due(backend.records, "check-tests")
        await workspace.until(lambda: any("All tests pass." in post.get("markdown_text", "") for post in workspace.posts))
        result = workspace.posts[-1]
        assert result["channel"] == "C1" and "thread_ts" not in result, "it is a message of its own, not under another one"
        assert result["markdown_text"].endswith("_This comes every weekday at 09:00 (America/New_York). Write here to change or stop it._")
        await until(lambda: backend.records.latest_request(f"slack:T1:C1:{result['ts']}"))
        [after] = await backend.records.routines()
        assert after.next_at > datetime.now(UTC) and run_of(after.last_request) == "check-tests"
        await workspace.say("I don't need this any more. Stop it", "5.0", channel="C1", thread=result["ts"])
        await workspace.until(lambda: "Removed. It does not run any more." in workspace.texts(result["ts"]))
    assert await backend.records.routines() == []


async def test_the_word_stop_under_a_result_stops_the_routine(department, workspace, backend):
    async def manager(request, call):
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="All tests pass.")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    await backend.records.save_routine(routine(next_at=datetime.now(UTC) - timedelta(minutes=1)))
    async with running(rt, ["manager"]), connected(rt):
        await until(lambda: backend.records.latest_request("slack:T1:D1:9.0"))
        await workspace.say("stop", "5.0", thread="9.0")
        assert workspace.texts("9.0") == [
            "The routine `check` is stopped. It ran every day at 09:00 (America/New_York). To have it back, write here when it should run."
        ]
        await workspace.say("stop", "5.1", thread="9.0")
        assert workspace.texts("9.0")[1] == "Nothing is going on here now."
    assert await backend.records.routines() == []


async def test_a_one_time_routine_runs_once_and_is_gone(department, workspace, backend):
    async def manager(request, call):
        await call("update_plan", markdown=DONE)
        if "one run of a routine" in request.prompt:
            return await call("finish", status="done", summary="Call the bank.")
        return await call(
            "finish",
            status="done",
            summary=await call("set_routine", name="bank", request="Say: call the bank", times=["17:00"], on="2099-01-05"),
        )

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Remind me on January 5, 2099 at 5 to call the bank", "1.0")
        await workspace.until(lambda: any("once, on Monday, January 5, at 17:00" in text for text in workspace.texts("1.0")))
        await due(backend.records, "bank")
        await workspace.until(lambda: any("Call the bank." in post.get("markdown_text", "") for post in workspace.posts))
    assert await backend.records.routines() == []
    assert len([post for post in workspace.posts if "Call the bank." in post.get("markdown_text", "")]) == 1


async def test_a_run_with_nothing_to_tell_posts_nothing(department, workspace, backend):
    async def manager(request, call):
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    await backend.records.save_routine(routine(next_at=datetime.now(UTC) - timedelta(minutes=1)))
    async with running(rt, ["manager"]), connected(rt):

        async def is_done():
            return [request.status for request in (await backend.records.overview()).requests] == ["done"]

        await until(is_done)
        await workspace.say("notes", "1.0")  # answered after what was in the outbox
        await workspace.until(lambda: workspace.texts("1.0"))
    assert len(workspace.posts) == 1


async def test_each_time_starts_once_and_never_on_top_of_an_open_run(department, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    records, managers = backend.records, rt.registry.managers()
    await records.save_routine(routine(next_at=datetime.now(UTC) - timedelta(days=3)))
    [seen] = await records.routines()
    [first] = await start_routines(backend, rt.names, managers)
    assert run_of(first) == "check" and await records.time_zone(first) == NEW_YORK
    assert await records.started_by_itself(first), "so it waits at the daily limit"
    assert await start_routines(backend, rt.names, managers) == [], "three days that were missed are one run"
    manager, task = new_request("manager", "again", "routine", "req-check-2020-01-01-0900")
    assert not await records.pass_routine(seen, datetime.now(UTC), (manager, task)), "another machine that saw the same time is too late"
    assert await records.request_status(manager.request_id) is None
    await due(records, "check")
    assert await start_routines(backend, rt.names, managers) == [], "the first run is still open"
    [left_out] = await records.routines()
    assert left_out.next_at > datetime.now(UTC) and left_out.last_request == first
    await records.stop(first, managers)
    await due(records, "check", timedelta(minutes=2))
    assert len(await start_routines(backend, rt.names, managers)) == 1, "a run that was stopped holds up nothing"


async def test_one_for_a_manager_that_is_gone_does_not_hold_up_the_others(department):
    rt, _ = make_runtime(department, {})
    long_ago = datetime.now(UTC) - timedelta(hours=2)
    gone = routine("gone", next_at=long_ago)
    gone.target = "old-manager"
    await rt.records.save_routine(gone)
    await rt.records.save_routine(routine("check", next_at=long_ago + timedelta(hours=1)))
    assert [run_of(id_) for id_ in await start_routines(rt.backend, rt.names, rt.registry.managers())] == ["check"]


BAD = [
    ({"times": ["25:00"]}, "is not a time"),
    ({"times": []}, "1 to 24 times"),
    ({"days": ["someday"]}, "days are some of"),
    ({"on": "2020-01-01"}, "that time has passed"),
    ({"on": "tomorrow"}, "A date is like"),
    ({"time_zone": "Mars/Olympus"}, "a time zone like"),
    ({"name": "!!"}, "short name"),
]


@pytest.mark.parametrize("args, problem", BAD, ids=[problem for _, problem in BAD])
async def test_a_routine_that_makes_no_sense_is_refused(department, args, problem):
    answers = []

    async def manager(request, call):
        answers.append(await call("set_routine", **{"name": "check", "request": "Check", "times": ["09:00"]} | args))
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager})
    await send_request(rt.backend, rt.names, "manager", "Do it", "slack", "slack:T1:D1:1.0", time_zone="UTC")
    async with running(rt, ["manager"]):
        await until(lambda: answers)
    assert problem in answers[0] and await rt.records.routines() == []


@pytest.mark.parametrize("where", ["terminal", "by itself"])
async def test_only_a_person_in_slack_sets_one_up(department, where):
    """What an agent reads while nobody is there must not leave something behind that starts by itself."""
    answers = []

    async def manager(request, call):
        answers.append(await call("set_routine", name="check", request="Check", times=["09:00"], time_zone="UTC"))
        answers.append(await call("remember", text="Reports are tables"))
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager})
    conversation = "terminal:mac:/x" if where == "terminal" else "slack-channel:C1"
    await send_request(rt.backend, rt.names, "manager", "Do it", "schedule", conversation, by_itself=where == "by itself")
    async with running(rt, ["manager"]):
        await until(lambda: len(answers) == 2)
    if where == "terminal":
        assert "only for requests that came from Slack" in answers[0] and "Remembered" in answers[1]
    else:
        assert all("only the manager that a person is writing with" in answer for answer in answers)
    assert await rt.records.routines() == []
