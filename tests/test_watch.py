"""The live page (R36): how it says each agent stands, and who can open it."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest

from vdept.channels.watch import LINES, action, describe, serve, work
from vdept.records.base import FOR_PERSON, MAIN, PERSON, VD_MERGES, Agent, Member, Message, Overview, Pull, Request, Run, Task
from vdept.records.memory import MemoryRecords

START = datetime(2026, 12, 18, 12, tzinfo=UTC)


def a_run(result=None, seconds: float | None = 60.0, **more) -> Run:
    return Run("worker", "abc", "a", "worker-1", started_at=START, seconds=seconds, result=result, **more)


def a_worker(status="working", runs=(), machine: str | None = "a", is_open=True, **more) -> Member:
    agent = Agent("worker-1", "req-1", "worker", "b", manager_id="manager-1", name="api", status=status, machine=machine, **more)
    return Member(agent, Task(agent.id, "Build it", status=status, result="Built it" if status == "done" else ""), is_open, list(runs))


def a_boss(status="working", result="") -> Member:
    agent = Agent("manager-1", "req-1", "manager", "b", status=status)
    return Member(agent, Task(agent.id, "Build it", status=status, result=result), True, [])


def shown(worker: Member, boss: Member | None = None, messages=(), pulls=(), entries=None) -> dict[str, tuple[str, str]]:
    overview = Overview([Request("req-1", "Build it", "working")], [boss or a_boss(), worker], list(pulls))
    [request] = describe(overview, messages, entries or {})
    return {agent["id"]: (agent["state"], agent["doing"]) for agent in request["agents"]}


def used(tool: str, **given) -> dict:
    return {
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": "Now"}, {"type": "tool_use", "name": tool, "input": given}]},
    }


@pytest.mark.parametrize(
    ("worker", "state", "doing"),
    [
        (a_worker(runs=[a_run()]), "work", "Thinking"),
        (a_worker(runs=[a_run("done"), a_run(about="code review")]), "review", "Code review"),
        (a_worker(runs=[a_run("failed")], machine=None), "fail", "Its last run failed, trying again"),
        (a_worker(runs=[a_run()], machine=None), "wait", "Was cut off, waits to go on"),
        (a_worker("waiting", machine=None), "wait", "Waits for a free worker"),
        (a_worker("waiting", failed_starts=2), "fail", "Cannot prepare its workspace, trying again"),
        (a_worker("blocked", machine=None), "idle", "Waits for its manager to decide"),
        (a_worker("done", [a_run("done")], machine=None, is_open=False), "done", "Built it"),
    ],
)
def test_how_an_agent_stands(worker, state, doing):
    assert shown(worker)["worker-1"] == (state, doing)


def test_a_stopped_request_shows_who_stopped_it():
    overview = Overview(
        [Request("req-1", "Build it", "stopped")], [a_boss("blocked"), a_worker("blocked", machine=None), a_worker("done")], []
    )
    [request] = describe(overview, (), {})
    assert [agent["doing"] for agent in request["agents"]] == ["Stopped by the person", "Stopped by the person", "Built it"]


def test_an_agent_that_has_nothing_to_show_yet_shows_its_task():
    overview = Overview([Request("req-1", "Build it", "working")], [a_boss(), a_worker(runs=[a_run()])], [])
    [request] = describe(overview, [], {})
    assert [agent["task"] for agent in request["agents"]] == ["Build it", "Build it"]


def test_a_manager_waits_for_its_team():
    assert shown(a_worker())["manager-1"] == ("idle", "Waits for 1 report")
    done = a_worker("done", machine=None, is_open=False)
    pull = Pull("https://github.com/acme/web/pull/7", "worker-1", "web", 7, "b", "c")
    assert shown(done, pulls=[pull]) == {"manager-1": ("idle", "Waits for 1 merge"), "worker-1": ("merge", "Merge web #7")}
    pull.is_held = True
    assert shown(done, pulls=[pull])["worker-1"][0] == "done", "nobody should merge what did not pass"


def test_a_question_waits_for_the_person_until_they_write():
    question = Message("req-1", "manager-1", PERSON, "Which colour?", expects_reply=True, created_at=START)
    update = Message("req-1", "manager-1", PERSON, "Started", created_at=START)
    answer = Message("req-1", PERSON, "manager-1", "Blue", expects_reply=True, created_at=START)
    assert shown(a_worker(), messages=[question, update])["manager-1"] == ("ask", "Which colour?")
    assert shown(a_worker(), messages=[question, answer])["manager-1"][0] == "idle"
    assert shown(a_worker(), messages=[update])["manager-1"][0] == "idle"
    assert shown(a_worker(), a_boss("blocked", "I need a key"))["manager-1"] == ("ask", "I need a key")


def test_a_run_that_nobody_saw_end_has_no_end():
    overview = Overview([Request("req-1", "x", "working")], [a_worker(runs=[a_run("done"), a_run("crashed", None), a_run()])])
    [request] = describe(overview, [], {})
    runs = [(run["end"], run["result"]) for run in request["agents"][0]["runs"]]
    assert runs == [(START.timestamp() + 60, "done"), (None, "crashed"), (None, "working")]


def test_what_an_agent_does_is_its_newest_tool():
    assert action([used("Read", file_path="/a/b.py"), used("Edit", file_path="/a/c.py"), {"type": "user"}]) == "Editing c.py"
    assert action([used("Bash", command="pytest", description="Run the tests")]) == "Run the tests"
    assert action([used("Bash", command="curl -H 'token: x'")]) == "Running a command", "a command can hold a secret"
    assert action([used("ToolSearch", query="x")]) == "Looking for a tool"
    assert action([used("mcp__vdept__assign_task", task="x")]) == "Assign task"
    assert action([]) == action([{"type": "assistant", "message": {"content": "Hi"}}]) == "Thinking"


def test_the_wall_shows_what_an_agent_says_and_writes_but_nothing_that_can_hold_a_secret():
    failed = {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "token=abc"}]}}
    entries = [
        {"type": "user", "message": {"content": "Build it"}},
        used("Edit", file_path="/a/b.py", old_string="x", new_string="def b():\n    return 1"),
        used("Bash", command="curl -H 'token: abc'", description="Call it"),
        failed,
        used("Write", file_path="/a/.env", content="TOKEN=abc"),
        used("Write", file_path="/a/prod.pem", content="abc"),
    ]
    assert [line for line in work(entries) if line != ("say", "Now")] == [
        ("do", "Editing b.py"),
        ("add", "def b():"),
        ("add", "    return 1"),
        ("do", "Call it"),
        ("bad", "That did not work"),
        ("do", "Editing .env"),
        ("do", "Editing prod.pem"),
    ]
    long = work([used("Write", file_path="a.txt", content="\n".join("y" * 5000 for _ in range(500)))])
    assert len(long) == LINES and all(len(text) == 600 and text.endswith("...") for _, text in long)
    said = {"type": "assistant", "message": {"content": [{"type": "text", "text": "**Not covered:** x\n\nDone"}]}}
    assert work([said]) == [("say", "Not covered: x"), ("say", "Done")]
    assert work([{"type": "summary"}, {"type": "assistant", "message": {"content": "Hi"}}]) == []


async def get(port: int, path: str, host: str = "localhost") -> tuple[int, str]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    head, _, body = (await reader.read()).decode().partition("\r\n\r\n")
    writer.close()
    return int(head.split()[1]), body


async def test_the_page_is_for_this_machine_only_and_survives_a_database_that_is_away():
    records = MemoryRecords()
    boss = Agent("manager-1", "req-1", "manager", "b")
    await records.create_request("Build it", boss, Task(boss.id, "Build it"))
    projects = {"shop": records, "site": MemoryRecords()}
    async with await serve(projects, 0) as server:
        [(address, port)] = [socket.getsockname() for socket in server.sockets]
        assert address == "127.0.0.1"
        assert "<title>Virtual Department</title>" in (await get(port, "/"))[1]
        assert (await get(port, "/watch.js"))[0] == 200
        status, body = await get(port, "/data")
        [shop, site] = json.loads(body)["projects"]
        assert json.loads(body)["version"] == json.loads((await get(port, "/data"))[1])["version"], "the page would load itself again"
        assert status == 200 and (shop["name"], site) == ("shop", {"name": "site", "requests": []})
        assert shop["requests"][0]["agents"][0]["doing"] == "Waits to start"
        lock = await records.take(boss.id, "a")
        await records.save_session(lock, MAIN, [used("Read", file_path="/a/b.py")])
        assert json.loads((await get(port, "/work?agent=manager-1&agent=nobody"))[1]) == {
            "manager-1": [["say", "Now"], ["do", "Reading b.py"]]
        }
        assert json.loads((await get(port, "/work"))[1]) == {}
        for path in ("/data", "/work?agent=manager-1"):
            assert (await get(port, path, host="evil.example"))[0] == 403
        assert (await get(port, "/../cli.py"))[0] == 404
    async with await serve(projects, 0, ["mini.tail1.ts.net"]) as server:
        port = server.sockets[0].getsockname()[1]
        assert (await get(port, "/data", host="mini.tail1.ts.net"))[0] == 200
        assert (await get(port, "/data", host="evil.example"))[0] == 403
        assert (await get(port, "/data"))[0] == 200

        async def away(request_id=None):
            raise OSError("connection refused")

        records.overview = away
        assert (await get(port, "/data"))[0] == 503


def test_a_pull_request_that_vd_merges_does_not_ask_for_the_person():
    pull = Pull("https://github.com/acme/backend/pull/7", "worker-1", "backend", 7, "b", "c", told=[VD_MERGES])
    done = a_worker("done", [a_run("done")], machine=None, is_open=False)
    assert shown(done, pulls=[pull])["worker-1"] == ("wait", "VD merges backend #7 once its checks pass")
    pull.told.append(FOR_PERSON)
    assert shown(done, pulls=[pull])["worker-1"] == ("merge", "Merge backend #7")
