"""What people ask VD to remember (R73)."""

# ruff: noqa: F811  the fixtures come from test_slack

from __future__ import annotations

from conftest import make_runtime
from test_flow import running
from test_slack import DONE, backend, connected, workspace  # noqa: F401  two fixtures

from vdept.runtime.notes import LONGEST, MOST


async def test_every_later_request_and_its_workers_know_it_until_it_is_forgotten(department, workspace, backend):
    prompts = {}

    async def manager(request, call):
        prompt = request.prompt
        await call("update_plan", markdown=DONE)
        if "Remember" in prompt:
            return await call("finish", status="done", summary=await call("remember", text="Reports are\n tables"))
        if "Rather lists" in prompt:
            return await call("finish", status="done", summary=await call("remember", text="Reports are lists", replaces=1))
        if "Forget" in prompt:
            answer = await call("forget", number=1)
            assert "there is no note 1" in await call("forget", number=1)
            return await call("finish", status="done", summary=answer)
        if "A person sent" in prompt:
            prompts["manager"] = prompt
            return await call("assign_task", role="worker", task="Build it", name="report", repos=["backend"], files=[])
        return await call("finish", status="done", summary="Built.")

    async def worker(request, call):
        prompts["worker"] = request.prompt
        return await call("finish_task", status="done", summary="did it")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt), connected(rt):
        await workspace.say("What do you remember?", "1.0")
        assert "Nothing yet" in workspace.texts("1.0")[0]
        await workspace.say("Remember that I want tables", "2.0")
        await workspace.until(lambda: any("Remembered as note 1" in text for text in workspace.texts("2.0")))
        await workspace.say("Build a report", "3.0")
        await workspace.until(lambda: "Built." in workspace.texts("3.0"))
        assert all("1. Reports are tables" in prompts[who] for who in ("manager", "worker"))
        await workspace.say("Rather lists", "2.1", thread="2.0")
        await workspace.until(lambda: len(workspace.texts("2.0")) == 2)
        await workspace.say("notes", "4.0")
        assert workspace.texts("4.0")[0].startswith("**What you asked me to remember**\n- Reports are lists\n")
        await workspace.say("Forget it", "5.0")
        await workspace.until(lambda: "Forgotten." in workspace.texts("5.0"))
    assert await backend.records.notes() == []
    assert (await backend.records.save_note("Next")).number == 2, "a number never means another note later"


async def test_the_notes_stay_few_and_short(department, workspace):
    answers = []

    async def manager(request, call):
        answers.append(await call("remember", text="x" * (LONGEST + 1)))
        answers.append(await call("remember", text="one more"))
        answers.append(await call("remember", text="in its place", replaces=2))
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager})
    for number in range(MOST):
        await rt.records.save_note(f"note {number}")
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Remember", "1.0")
        await workspace.until(lambda: "ok" in workspace.texts("1.0"))
    assert "characters" in answers[0] and "already" in answers[1] and "Remembered as note 2" in answers[2]
