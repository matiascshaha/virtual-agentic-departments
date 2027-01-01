"""Requests that start every day, by `vd start-due` (R39)."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
import yaml
from conftest import make_backend, make_runtime
from test_flow import running
from test_slack import connected, workspace  # noqa: F401  a fixture
from typer.testing import CliRunner

from vdept.channels.terminal import send_request
from vdept.cli import app
from vdept.department.validate import validate
from vdept.runtime import schedules
from vdept.runtime.schedules import start_due

NIGHTLY = {
    "name": "maintenance",
    "at": "02:00",
    "time_zone": "America/New_York",
    "target": "manager",
    "request": "Remove unused code.",
}


def schedule(department, *entries: dict, **project) -> None:
    file = department / "project.yaml"
    file.write_text(yaml.safe_dump(yaml.safe_load(file.read_text()) | project | {"schedules": list(entries)}))


@pytest.fixture
def clock(monkeypatch):
    """Sets the time, which is written with its distance to UTC."""

    def set_time(text: str) -> None:
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(text).astimezone(tz)

        monkeypatch.setattr(schedules, "datetime", Clock)

    return set_time


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


async def due(rt) -> list[str]:
    return await start_due(rt.project, rt.backend, rt.names)


async def requests(rt) -> list[str]:
    return [request.id for request in (await rt.records.overview()).requests]


async def finish(rt, request_id: str) -> None:
    boss = await rt.records.first_manager(request_id)
    lock = await rt.records.take(boss.id, "a")
    task = await rt.records.latest_task(boss.id)
    await rt.records.begin(lock, task.id)
    await rt.records.report(lock, task.id, "done", "ok", finished=True, agent_status="done")
    await rt.records.close(lock)


async def test_it_starts_once_a_day_when_its_time_has_passed(department, clock, backend):
    schedule(department, NIGHTLY)
    rt, _ = make_runtime(department, {}, backend=backend)
    clock("2026-12-23T01:59-05:00")
    await due(rt)
    assert await requests(rt) == []
    clock("2026-12-23T07:00+00:00")
    started = await asyncio.gather(*(due(rt) for _ in range(3)))
    assert ["req-maintenance-2026-12-23"] in started and await due(rt) == []
    assert await requests(rt) == ["req-maintenance-2026-12-23"]
    task = await rt.records.latest_task((await rt.records.first_manager("req-maintenance-2026-12-23")).id)
    assert task.instructions == "Remove unused code." and task.is_sent


async def test_nothing_starts_while_the_last_one_is_open_and_a_missed_night_is_made_up_once(department, clock, backend):
    schedule(department, NIGHTLY)
    rt, _ = make_runtime(department, {}, backend=backend)
    clock("2026-12-23T02:00-05:00")
    await due(rt)
    clock("2026-12-26T15:00-05:00")
    await due(rt)
    assert await requests(rt) == ["req-maintenance-2026-12-23"]
    await finish(rt, "req-maintenance-2026-12-23")
    await due(rt)
    await due(rt)
    assert await requests(rt) == ["req-maintenance-2026-12-26", "req-maintenance-2026-12-23"]
    await finish(rt, "req-maintenance-2026-12-26")
    await due(rt)
    assert len(await requests(rt)) == 2, "today's is done"


async def test_nothing_starts_while_the_one_that_started_fresh_is_open(department, clock, backend):
    schedule(department, NIGHTLY | {"slack_channel": "C7"}, channels=[{"adapter": "slack", "target": "manager"}])
    rt, _ = make_runtime(department, {}, backend=backend)
    clock("2026-12-23T02:00-05:00")
    [first] = await due(rt)
    await rt.records.set_conversation(first, "slack:T1:C7:1.0")
    await rt.records.stop(first, rt.registry.managers())
    await send_request(rt.backend, rt.names, "manager", "Again", "slack", "slack:T1:C7:1.0", "req-restart-c7-1", instead_of=first)
    clock("2026-12-24T02:00-05:00")
    assert await due(rt) == []
    await finish(rt, "req-restart-c7-1")
    assert await due(rt) == ["req-maintenance-2026-12-24"]


async def test_its_thread_in_slack_works_like_any_other(department, clock, backend, workspace):  # noqa: F811
    schedule(department, NIGHTLY | {"slack_channel": "C7"}, channels=[{"adapter": "slack", "target": "manager"}])

    async def manager(request, call):
        if "Keep it" in request.prompt:
            return await call("message_human", text="I kept it")
        await call("message_human", text="May I remove a.py?", expects_reply=True)
        return "waiting"

    clock("2026-12-23T03:00-05:00")
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await due(rt)
        await workspace.until(lambda: any("May I remove a.py?" in text for text in workspace.texts("9.0")))
        await workspace.say("Keep it", "9.99", channel="C7", thread="9.0")
        await workspace.until(lambda: "I kept it" in workspace.texts("9.0"))
    opening, *_ = workspace.posts
    assert opening["channel"] == "C7" and "thread_ts" not in opening and opening["markdown_text"].startswith("**Maintenance**")
    assert {post["channel"] for post in workspace.posts} == {"C7"}
    assert len([post for post in workspace.posts if "thread_ts" not in post]) == 1


@pytest.mark.parametrize(
    "change, problem",
    [
        ({"at": 720}, "at"),
        ({"at": "24:00"}, "at"),
        ({"time_zone": "New York"}, "is not a time zone"),
        ({"name": "Night work"}, "must be lowercase"),
        ({"name": "often"}, "is taken"),
        ({"name": "n" * 39}, "too long for a CronJob"),
        ({"target": "nobody"}, "is not a listed agent"),
        ({"target": "worker"}, "must be a manager"),
        ({"slack_channel": "C7"}, "needs the slack adapter"),
    ],
)
def test_a_wrong_schedule_is_an_error(department, change, problem):
    schedule(department, NIGHTLY | change)
    _, issues = validate(department)
    assert problem in "\n".join(map(str, issues))


def test_two_schedules_cannot_share_a_name(department):
    schedule(department, NIGHTLY)
    assert validate(department)[1] == []
    schedule(department, NIGHTLY, NIGHTLY)
    assert "same name" in str(validate(department)[1][0])


def test_the_command_starts_what_is_due_and_stops(department, nats_url, database):
    schedule(department, NIGHTLY | {"at": "00:00"})
    command = ["start-due", "-p", str(department), "--nats", nats_url, "--database", database]
    first, second = CliRunner().invoke(app, command), CliRunner().invoke(app, command)
    assert first.exit_code == 0 and "Started req-maintenance-" in first.output, first.output
    assert second.exit_code == 0 and "Nothing to start." in second.output, second.output
