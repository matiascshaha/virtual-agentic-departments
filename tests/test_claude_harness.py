"""The Claude Agent SDK harness. The live test runs only with VD_LIVE=1 and Claude credentials."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from claude_agent_sdk import ResultMessage
from conftest import make_runtime, read_remote_file

from vdept.channels.terminal import is_final, outbox, send_request
from vdept.department.config import load_agent
from vdept.harness import claude
from vdept.harness.base import HarnessRequest, ToolError, ToolSpec, schema
from vdept.harness.claude import ClaudeHarness, _sdk_tool
from vdept.records.base import Agent, Task
from vdept.records.memory import MemoryRecords
from vdept.records.postgres import open_records
from vdept.records.sessions import AgentSession
from vdept.runtime.department import start


async def test_tool_errors_reach_the_model_as_error_results():
    async def handler(args):
        if args["n"] < 0:
            raise ToolError("n must be positive")
        return f"got {args['n']}"

    wrapped = _sdk_tool(ToolSpec("count", "Count.", schema({"n": {"type": "integer"}}), handler))
    assert await wrapped.handler({"n": 2}) == {"content": [{"type": "text", "text": "got 2"}]}
    assert await wrapped.handler({"n": -1}) == {"content": [{"type": "text", "text": "n must be positive"}], "is_error": True}


async def a_session(records=None) -> AgentSession:
    records, me = records or MemoryRecords(), Agent(id="worker-1", request_id="req-1", role="worker", branch="req-1/main")
    await records.create_request("Say hi", me, Task(me.id, "Say hi"))
    return AgentSession(records, await records.take(me.id, "machine"))


def a_request(department, session: AgentSession, resume: bool) -> HarnessRequest:
    agent = load_agent(department / "agents" / "worker.md")
    return HarnessRequest(
        agent, "Be brief.", "Say hi", department, session.id, resume, [], max_budget_usd=5.0, timeout_s=60.0, session=session
    )


async def answer_like_claude(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """The same short answer, at the same price, to each call of the Messages API."""
    head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
    if length := next((int(line.split(":")[1]) for line in head.splitlines() if line.startswith("content-length:")), 0):
        await reader.readexactly(length)
    usage = {"input_tokens": 20000, "output_tokens": 500}
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [], "usage": usage}
    events = [
        {"type": "message_start", "message": message | {"stop_reason": None, "stop_sequence": None}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi."}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 500}},
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    writer.write(f"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\n{body}".encode())
    await writer.drain()
    writer.close()


@pytest.mark.parametrize("kind", ["memory", "postgres"])
async def test_a_resumed_run_costs_only_its_own_part_of_the_session(department, tmp_path, monkeypatch, kind, request):
    """With the real Claude Code, because the session's total is in a format of its own. Each machine resumes from the store alone."""
    for name in [name for name in os.environ if name.startswith(("CLAUDE", "ANTHROPIC"))]:
        monkeypatch.delenv(name)
    server = await asyncio.start_server(answer_like_claude, "127.0.0.1", 0)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
    records = await open_records(request.getfixturevalue("database"), "vd_demo") if kind == "postgres" else None
    harness, session = ClaudeHarness(), await a_session(records)
    costs = []
    for machine in ("a", "b", "c"):  # each has only what the session store has
        monkeypatch.setenv("HOME", str(tmp_path / machine))
        result = await harness.run(a_request(department, session, resume=bool(costs)))
        assert (result.text, result.error) == ("Hi.", None)
        costs.append(result.cost_usd)
    server.close()
    assert len(await session.load({"project_key": "", "session_id": session.id})) > 3
    await session.records.aclose()
    assert costs[0] > 0 and costs == pytest.approx([costs[0]] * 3)


async def test_a_cost_that_claude_code_does_not_tell_is_unknown(department, monkeypatch):
    async def no_cost(prompt, options):
        yield ResultMessage("success", 1, 1, False, 1, "s", result="Hi.")

    monkeypatch.setattr(claude, "query", no_cost)
    result = await ClaudeHarness().run(a_request(department, await a_session(), resume=False))
    assert (result.text, result.cost_usd) == ("Hi.", None)


@pytest.mark.skipif(os.environ.get("VD_LIVE") != "1", reason="live model test: set VD_LIVE=1 (spends real money)")
async def test_live_worker_task(department, remotes):
    """One real worker task, cheaply capped: the manager is scripted, the worker is Claude."""

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call(
                "assign_task",
                role="worker",
                task="Create a file named hello.txt containing exactly the word hello, then finish the task.",
                repos=["backend"],
            )
            return "assigned"
        await call("finish", status="blocked", summary=request.prompt[:2000])
        return "reported"

    rt, _ = make_runtime(department, {"manager": manager})
    harness = ClaudeHarness()
    scripted = rt.harness

    class Mixed:
        async def run(self, request):
            return await (harness if request.agent.name == "worker" else scripted).run(request)

    rt.harness = Mixed()
    rt.agents["worker"].header.max_budget_usd = 1.0
    stop = asyncio.Event()
    tasks = start(rt, stop, ["manager", "worker"])
    try:
        req = await send_request(rt.backend, rt.names, "manager", "hello file")
        async with asyncio.timeout(600):
            async for env in outbox(rt.backend.bus, rt.names, req, from_start=True):
                if is_final(env) or env.type == "task.blocked":
                    break
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert "worker reports done" in env.payload["summary"], env.payload["summary"]
    assert (read_remote_file(remotes / "backend.git", f"{req}/main", "hello.txt") or "").strip() == "hello"
    assert await rt.records.session_parts((await rt.records.team(env.reply_to))[0].agent.id) == [
        "main"
    ]  # the session was stored for resume
