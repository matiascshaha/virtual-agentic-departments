"""One requirements document (R60) and one table of design decisions (R66) per project, in its context repo, that every request reads and adds to."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_backend, make_runtime, read_remote_file
from test_flow import TIMEOUT, collect_until_final, running
from test_worker_mail import run_request

from vdept.channels.terminal import send_request
from vdept.department.config import Repo
from vdept.git import clone
from vdept.runtime.plan import DECISIONS, REQUIREMENTS, push_context

HEAD = "| ID | Requirement | From |\n| --- | --- | --- |\n"
REFUNDS = "| R1 | Refunds within 30 days | person |\n"
EXPORT = "| R1 | Orders can be exported | person |\n"
EXPO = "| ID | Decision | Why |\n| --- | --- | --- |\n| D1 | Expo | one codebase |\n"


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


async def test_another_request_and_a_worker_read_a_requirement_at_once(department, remotes, backend):
    second_has_read, read = asyncio.Event(), {}

    async def manager(request, call):
        document = request.cwd / "context" / REQUIREMENTS
        if "\n\nRefund orders\n\n" in request.prompt:
            assert "no requirements document yet" in request.prompt
            document.write_text(HEAD + REFUNDS)
            assert "shared" in await call("save_requirements")
            await call("assign_task", role="worker", task="Add refunds")
            await send_request(rt.backend, rt.names, "manager", "Refund any time")
            await asyncio.wait_for(second_has_read.wait(), TIMEOUT)  # the first request is still in its first turn
        elif "\n\nRefund any time\n\n" in request.prompt:
            assert "Read them before you plan" in request.prompt
            read["another request"] = document.read_text()
            second_has_read.set()
        elif "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "ok"

    async def worker(request, call):
        read["a worker"] = (request.cwd / "context" / REQUIREMENTS).read_text()
        await call("finish_task", status="done", summary="nothing to change")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "Refund orders")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert read == {"another request": HEAD + REFUNDS, "a worker": HEAD + REFUNDS}


async def test_a_design_decision_is_shared_with_the_plan(department, backend):
    second_has_read, read = asyncio.Event(), {}

    async def manager(request, call):
        decisions = request.cwd / "context" / DECISIONS
        if "\n\nBuild an app\n\n" in request.prompt:
            assert "no design decisions written down yet" in request.prompt
            decisions.write_text(EXPO)
            assert "pushed" in await call("update_plan", markdown="# Plan")
            await call("assign_task", role="worker", task="Set it up")
            await send_request(rt.backend, rt.names, "manager", "Add a screen")
            await asyncio.wait_for(second_has_read.wait(), TIMEOUT)  # the first request is still in its first turn
        elif "\n\nAdd a screen\n\n" in request.prompt:
            assert "design-decisions.md. Read them before you plan" in request.prompt
            read["another request"] = decisions.read_text()
            second_has_read.set()
        elif "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "ok"

    async def worker(request, call):
        read["a worker"] = (request.cwd / "context" / DECISIONS).read_text()
        await call("finish_task", status="done", summary="nothing to change")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "Build an app")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert read == {"another request": EXPO, "a worker": EXPO}


@pytest.mark.parametrize("name", [REQUIREMENTS, DECISIONS])
async def test_two_requests_that_write_at_the_same_time_lose_nothing_unseen(department, remotes, tmp_path, name):
    rt, _ = make_runtime(department, {})
    first, second = [await clone(Repo(name="context", url=str(remotes / "context.git")), tmp_path / n, n) for n in ("first", "second")]
    for git, text in ((first, REFUNDS), (second, EXPORT)):
        (git.path / name).write_text(HEAD + text)
        (git.path / f"{git.path.name}.md").write_text("its plan\n")

    assert await push_context(rt, first, "first") == await push_context(rt, first, "nothing new"), "nothing to tell the first"
    pushed = await push_context(rt, second, "second")

    assert pushed.overtaken and not pushed.problem
    assert read_remote_file(remotes / "context.git", "main", name) == (second.path / name).read_text() == HEAD + REFUNDS
    assert read_remote_file(remotes / "context.git", "main", "second.md") == "its plan\n", "its plan still gets through"
    (second.path / name).write_text(HEAD + REFUNDS + EXPORT.replace("R1", "R2"))
    assert not (await push_context(rt, second, "again")).overtaken


async def test_there_is_nothing_to_save_before_the_document_is_written(department, backend):
    answers = []

    async def manager(request, call):
        answers.append(await call("save_requirements"))
        await call("finish", status="blocked", summary="x")
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager}, backend)
    await run_request(rt)
    assert "write it first" in answers[0]
