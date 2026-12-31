"""What must be tested is decided in the manager's plan, before the code is written (R59)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_runtime
from test_code_review import PASS, reviewer
from test_flow import TIMEOUT, collect_until_final
from test_many_agents import all_running
from test_worker_mail import run_request, until_mail

from vdept.channels.terminal import send_request

CASE = "- A refund on day 31 → refused, and the order is unchanged"
PLAN = f"# Plan\n\n## Test cases\n\n### refunds\n\n{CASE}\n"
MISSING = {
    "problems": [{"kind": "plan", "what": "The day 31 case has no test.", "evidence": CASE}],
    "suggestions": [],
}


async def test_a_change_without_a_test_for_a_planned_case_goes_back_to_its_worker(department):
    told, first_plan, worker_was_told = {}, [], []

    async def manager(request, call):
        told["manager"] = request.system_prompt
        if "A person sent a new request" in request.prompt:
            first_plan.extend(path.read_text() for path in (request.cwd / "context").rglob("plan.md"))
            await call("update_plan", markdown=PLAN)
            await call("assign_task", role="worker", task="Add refunds", repos=["backend"], name="refunds")
        elif "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "ok"

    async def worker(request, call):
        told["worker"] = request.system_prompt
        worker_was_told.append(request.prompt)
        repo = request.cwd / "repos" / "backend"
        (repo / ("test_refunds.py" if len(worker_was_told) > 1 else "refunds.py")).write_text("refunds = []\n")
        await call("finish_task", status="done", summary="added refunds")
        return "done"

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker})
    harness.answers, asked = reviewer(MISSING, PASS)
    assert "worker reports done" in await run_request(rt)

    assert "## Test cases" in first_plan[0], "a new plan has a place for them"
    assert CASE in asked[0].prompt and len(asked) == 2
    assert "The day 31 case has no test." in worker_was_told[1]
    told["reviewer"] = asked[0].system_prompt
    assert [who for who, prompt in told.items() if "## Test cases" not in prompt] == []


async def test_a_worker_that_started_before_the_cases_were_listed_gets_them(department):
    """So a manager can assign the work first (R59)."""
    at_work, saved = asyncio.Event(), []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            saved.append(await call("update_plan", markdown="# Plan\n\n## Test cases\n\n(none yet)\n"))
            await call("assign_task", role="worker", task="Add refunds", repos=["backend"], files=["backend/refunds.py"])
            await asyncio.wait_for(at_work.wait(), TIMEOUT)
            saved.append(await call("update_plan", markdown=PLAN))
            saved.append(await call("update_plan", markdown=PLAN + "\n## Steps\n\nall assigned\n"))
        elif "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "ok"

    async def worker(request, call):
        at_work.set()
        mail = await until_mail(request, CASE)
        await call("finish_task", status="done", summary=f"got {mail.count(CASE)}, then {await request.new_mail() or 'nothing'}")
        return "done"

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    assert "got 1, then nothing" in await run_request(rt)
    assert ["Sent what changed for them to worker-" in answer for answer in saved] == [False, True, False]


@pytest.mark.parametrize("way", ["update_plan", "save_requirements", "end of turn"])
async def test_a_convention_added_later_reaches_every_worker_at_work(department, way):
    """A manager that passes it on by hand can leave out a worker that needs it (R38). It also edits the plan as a file."""
    at_work, started, rule = asyncio.Event(), [], "- An entry that does not count is left out without checking its date"
    plan = "# Plan\n\n## Conventions\n\n- Amounts are in cents\n"

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=plan)
            for name in ("one", "two"):
                await call("assign_task", role="worker", task=f"Add {name}", repos=["backend"], files=[f"backend/{name}.py"])
            await asyncio.wait_for(at_work.wait(), TIMEOUT)
            if way == "update_plan":
                await call("update_plan", markdown=f"{plan}{rule}\n")
            else:
                next((request.cwd / "context").rglob("plan.md")).write_text(f"{plan}{rule}\n")
            if way == "save_requirements":
                (request.cwd / "context" / "requirements.md").write_text("# Requirements\n")
                await call("save_requirements")
        elif len(got) == 2:
            await call("finish", status="blocked", summary="seen")
        return "ok"

    async def worker(request, call):
        started.append(request)
        if len(started) == 2:
            at_work.set()
        got.append(await until_mail(request, rule))
        await call("finish_task", status="done", summary="done")
        return "done"

    got: list[str] = []
    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with all_running(rt, copies=2):
        request = await send_request(rt.backend, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, request), TIMEOUT)
    assert len(got) == 2 and all("Amounts are in cents" in mail and "test cases" not in mail for mail in got)


async def test_a_success_criterion_can_run_several_repos_together_on_main(department):
    """The way to test a case that needs pieces in separate repos."""
    log = []

    async def manager(request, call):
        (request.cwd / "repos" / "shared" / "draft.txt").write_text("not merged\n")
        await call(
            "update_plan",
            markdown="## Success criteria\n\n- [ ] run backend: test ! -e ../shared/draft.txt\n- [ ] run shared: ls README.md\n",
        )
        log.append(await call("check_criteria"))
        await call("finish", status="blocked", summary="checked")
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager})
    await run_request(rt)
    assert log[0].startswith("All criteria met."), log[0]
