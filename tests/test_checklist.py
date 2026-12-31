"""What a person sees of a request while it is worked on (R67), and how the manager says it."""

from __future__ import annotations

import pytest
from conftest import make_runtime
from test_flow import running
from test_pull_requests import until

from vdept.channels import slack_checklist
from vdept.channels.terminal import send_request
from vdept.harness.base import ToolError
from vdept.records.base import Agent, Member, Overview, Pull, Request, Step, Task
from vdept.runtime.plan import steps, with_status

PLAN = """# Plan

## Steps

| # | Step | Owner | Status | Depends on |
| --- | --- | :---: | --- | --- |
| 1 | **Cart** page, with `totals` | worker-0000000001 | in progress | |
| 2 | [Payments](https://a.example) | worker-0000000002 | ✅ merged | 1 |
| 3 | Emails \\| receipts | me | Not started | 1 |

## Success criteria

| 9 | Not a step | | done |
"""


def test_the_steps_are_the_rows_of_the_plan_in_plain_words():
    assert steps(PLAN) == [
        Step("Cart page, with totals", "working", "worker-0000000001"),
        Step("Payments", "done", "worker-0000000002"),
        Step("Emails | receipts", "to do", "me"),
    ]
    assert steps("# Plan\n\n## Steps\n\n- [ ] not a table\n") == [] and steps("") == []
    assert steps("## Steps\n\n| Piece | State |\n| - | - |\n| a | done |\n") == []


@pytest.mark.parametrize(
    ("said", "status"),
    [("to do", "to do"), ("todo", "to do"), ("", "to do"), ("not done", "to do"), ("waiting for 1", "to do"), ("Done (PR 12)", "done")]
    + [("in review", "working"), ("waiting to be merged", "working"), ("working", "working"), ("blocked", "to do")],
)
def test_other_words_for_a_status_are_understood(said, status):
    assert [step.status for step in steps(f"## Steps\n\n| Step | Status |\n| - | - |\n| a | {said} |\n")] == [status]


def test_marking_a_step_changes_one_cell():
    marked = with_status(PLAN, 3, "done")
    assert [step.status for step in steps(marked)] == ["working", "done", "done"]
    assert [line for line in PLAN.splitlines() if "Emails" not in line] == [line for line in marked.splitlines() if "Emails" not in line]
    with pytest.raises(ToolError, match="3 steps"):
        with_status(PLAN, 4, "done")


def overview(*members: Member, status: str = "working", pulls: tuple[Pull, ...] = (), planned: tuple[Step, ...] = ()) -> Overview:
    boss = Agent("manager-1", "req-1", "manager", "b", status="working", steps=list(planned))
    return Overview([Request("req-1", "Build it", status)], [Member(boss, Task("manager-1", "Build it"), True), *members], list(pulls))


def worker(number: int, name: str = "", status: str = "working", is_open: bool = True, task_status: str = "working") -> Member:
    agent = Agent(f"worker-{number}", "req-1", "worker", "b", "manager-1", name, status)
    return Member(agent, Task(agent.id, "x", status=task_status), is_open)


def shown(overview: Overview, before: tuple[str, ...] = (), has_question: bool = False) -> str:
    now = slack_checklist.of(overview, "shop", list(before), has_question)
    return now.blocks("req-1", can_tap=False)[0]["text"]["text"]


def test_an_agents_own_state_counts_for_more_than_the_plan():
    pull = Pull("https://github.com/acme/shop/pull/3", "worker-3", "shop", 3, "b", "c")
    planned = (Step("One", "to do", "worker-1"), Step("Two", "to do", "`worker-2`"), Step("Three", "working", "worker-3"))
    planned += (Step("Four <b>", "working", "worker-4"), Step("Five", "to do", "worker-10"))
    now = overview(
        worker(1), worker(2, task_status="waiting"), worker(3, status="done", is_open=False), worker(4, status="done", is_open=False),
        planned=planned, pulls=(pull,),
    )  # fmt: skip
    assert shown(now) == (
        "*On it* in shop\n✱ *One*\n○ Two\n✱ *Three* (<https://github.com/acme/shop/pull/3|waiting to be merged>)\n✓ Four &lt;b&gt;\n○ Five"
    )


def test_a_worker_with_more_steps_left_has_done_only_what_the_plan_says():
    done = worker(1, status="done", is_open=False)
    planned = (Step("One", "working", "worker-1"), Step("Two", "to do", "worker-1"))
    assert shown(overview(done, planned=planned)) == "*On it* in shop\n✓ One\n○ Two"


def test_without_steps_in_the_plan_the_agents_are_the_steps():
    assert shown(overview(worker(1, "the cart"), worker(2, "emails", "done", False))) == "*On it* in shop\n✱ *the cart*\n✓ emails"
    assert shown(overview()) == "*On it* in shop\n✱ *Reading what you wrote*"


def test_when_it_waits_stops_or_is_done():
    planned = (Step("Old", "done"), Step("New", "working"))
    assert shown(overview(planned=planned, status="blocked"), before=("Old",)) == "*Waiting for you* in shop\n✱ New"
    assert shown(overview(planned=planned), has_question=True).startswith("*Waiting for you*")
    assert shown(overview(planned=planned, status="stopped"), has_question=True).startswith("*Stopped*")
    assert shown(overview(planned=planned, status="done")) == "*Done* in shop\n✓ Old\n✓ New"


def test_a_long_plan_fits_in_one_slack_block():
    text = shown(overview(planned=tuple(Step(f"{n} " + "x" * 500, "to do") for n in range(60))))
    assert len(text) <= 3000 and text.endswith("and 35 more")


async def test_the_steps_and_their_changes_reach_the_records_at_once(department):
    seen, answers = [], []

    async def manager(request, call):
        async def now():
            [boss] = [m.agent for m in (await rt.records.overview()).members]
            seen.append([(step.name, step.status) for step in boss.steps])

        answers.append(await call("mark_step", step=9, status="done"))
        await call(
            "update_plan",
            markdown="## Steps\n\n| Step | Status |\n| - | - |\n| Cart | to do |\n\n## Success criteria\n\n- [x] review: ok\n",
        )
        await now()
        answers.append(await call("mark_step", step=1, status="working"))
        await now()
        return await call("finish", status="done", summary="The cart works")

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt, ["manager"]):
        await send_request(rt.backend, rt.names, "manager", "Build a cart")
        await until(lambda: _is(len(answers) == 2 and len(seen) == 2))
    assert seen == [[("Cart", "to do")], [("Cart", "working")]] and answers == [
        "ERROR: the plan has 0 steps, so there is no step 9",
        "Step 1 is working.",
    ]


async def _is(value: bool) -> bool:
    return value


async def test_a_message_to_the_person_is_sent_back_once_when_it_is_long_or_holds_ids(department):
    answers = []

    async def manager(request, call):
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        answers.append(await call("finish", status="done", summary=""))
        long = "Done: worker-0123456789 built it, see https://a.example/req-0123456789/x. " + "word " * 250
        answers.append(await call("message_human", text=long))
        answers.append(await call("message_human", text=long))
        answers.append(await call("finish", status="done", summary=""))
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager}, insists=False)
    async with running(rt, ["manager"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "Build a cart")
        await until(lambda: _is(len(answers) == 4))
        messages = await rt.records.messages([request_id])
    assert "the summary is empty" in answers[0]
    assert "worker-0123456789" in answers[1] and "req-" not in answers[1] and "words" in answers[1] and "Not sent yet" in answers[1]
    assert answers[2] == "Sent to the person." and answers[3].startswith("Reported done")
    assert len(messages) == 1
