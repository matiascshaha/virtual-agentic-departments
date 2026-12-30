"""What must be tested is decided in the manager's plan, before the code is written (R59)."""

from __future__ import annotations

import asyncio

from conftest import make_runtime
from test_code_review import PASS, reviewer
from test_flow import TIMEOUT
from test_worker_mail import run_request, until_mail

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
    assert ["Sent the new test cases to worker-" in answer for answer in saved] == [False, True, False]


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
