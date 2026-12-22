"""The manager decides what several pieces of work do the same way, and its workers and the review follow it (R38)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_backend, make_runtime
from test_code_review import PASS, reviewer
from test_flow import TIMEOUT
from test_worker_mail import run_request

CONVENTION = "- API errors look like {code, message}."
PLAN = f"# Plan\n\n## Conventions\n\n{CONVENTION}\n"


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


async def test_a_worker_finds_the_conventions_even_while_its_manager_is_still_at_work(department, backend):
    has_started, plans = asyncio.Event(), []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            assert "pushed" in await call("update_plan", markdown=PLAN)
            await call("assign_task", role="worker", task="Add refunds", repos=["backend"])
            await asyncio.wait_for(has_started.wait(), TIMEOUT)
        elif "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "ok"

    async def worker(request, call):
        plans.extend(path.read_text() for path in (request.cwd / "context").rglob("plan.md"))
        has_started.set()
        await call("finish_task", status="done", summary="nothing to change")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    await run_request(rt)
    assert plans == [PLAN]


async def test_a_convention_a_worker_asks_for_is_decided_by_its_manager_and_reaches_the_review(department, backend):
    answers: list = []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="worker", task="Add refunds", repos=["backend"])
        elif "What do API errors look like?" in request.prompt:
            await call("update_plan", markdown=PLAN)
            worker_id = request.prompt.split("(agent ")[1].split(")")[0]
            await call("send_message", to=worker_id, text=CONVENTION)
        elif "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "ok"

    async def worker(request, call):
        manager_id = request.prompt.split("Your manager's agent id: ")[1].split(".")[0]
        answers.append(await call("send_message", to=manager_id, text="What do API errors look like?", wait_minutes=1))
        (request.cwd / "repos/backend/refunds.py").write_text("refunds = []\n")
        await call("finish_task", status="done", summary="added refunds")
        return "done"

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    harness.answers, asked = reviewer(PASS)
    assert "worker reports done" in await run_request(rt)
    assert CONVENTION in answers[0]
    assert CONVENTION in asked[0].prompt.split("<plan>")[1].split("</plan>")[0], "the plan changed after the worker started"
