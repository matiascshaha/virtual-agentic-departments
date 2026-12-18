"""The Claude Agent SDK harness. The live test runs only with VD_LIVE=1 and Claude credentials."""

from __future__ import annotations

import asyncio
import os

import pytest
from conftest import make_runtime, read_remote_file

from vdept.channels.terminal import is_final, outbox, send_request
from vdept.harness.base import ToolError, ToolSpec, schema
from vdept.harness.claude import ClaudeHarness, _sdk_tool
from vdept.messages.naming import session_id
from vdept.runtime.department import start


async def test_tool_errors_reach_the_model_as_error_results():
    async def handler(args):
        if args["n"] < 0:
            raise ToolError("n must be positive")
        return f"got {args['n']}"

    wrapped = _sdk_tool(ToolSpec("count", "Count.", schema({"n": {"type": "integer"}}), handler))
    assert await wrapped.handler({"n": 2}) == {"content": [{"type": "text", "text": "got 2"}]}
    assert await wrapped.handler({"n": -1}) == {"content": [{"type": "text", "text": "n must be positive"}], "is_error": True}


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
    harness = ClaudeHarness(rt.sessions)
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
    assert await rt.sessions.exists(session_id((await rt.records.team(env.reply_to))[0].agent.id))  # the session was stored for resume
