"""Agent ids are made by the code, not by the agents (R46)."""

from __future__ import annotations

import asyncio
from functools import partial

import yaml
from conftest import add_agent, make_runtime
from test_flow import TIMEOUT, collect_until_final, running, wait_closed
from test_worker_mail import agent_id, run_request

from vdept.channels.terminal import send_request


def is_new(request) -> bool:
    return "A person sent a new request" in request.prompt


def edit_project(department, **changes) -> None:
    path = department / "project.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(path.read_text()) | changes, sort_keys=False))


async def test_the_same_name_twice_starts_two_agents_that_run_at_once(department):
    ids, sessions = [], []
    both = asyncio.Barrier(2)

    async def manager(request, call):
        if is_new(request):
            for task in ("build it", "document it"):
                ids.append(agent_id(await call("assign_task", role="worker", task=task, name="api")))
            ids.append(agent_id(await call("assign_task", role="worker", task="no name")))
            return "assigned"
        if request.prompt.count("(open)") == 0:
            await call("finish", status="blocked", summary="all back")
        return "noted"

    async def worker(request, call):
        sessions.append(request.session_id)
        if "no name" not in request.prompt:
            await asyncio.wait_for(both.wait(), TIMEOUT)  # passes only if both run at the same time
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    async with running(rt), running(make_runtime(department, {"worker": worker}, backend=rt.backend, copy_id="b")[0], ["worker"]):
        req = await send_request(rt.backend, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert seen[-1].payload["summary"] == "all back"
    assert len(set(ids)) == 3 and len(set(sessions)) == 3


async def test_an_agent_goes_on_only_by_the_id_the_manager_was_given(department):
    sessions, replies, prompts = [], [], []

    async def manager(request, call):
        prompts.append(request.prompt)
        if is_new(request):
            replies.append(await call("assign_task", role="worker", task="build", name="api"))
            return "assigned"
        known = agent_id(replies[0])
        if len(sessions) == 1:
            replies.append(await call("assign_task", role="worker", task="more", agent=known[:-1]))
            replies.append(await call("send_message", to=known[:-1], text="hi"))
            replies.append(await call("assign_task", role="worker", task="more", agent=known))
            return "assigned again"
        await call("finish", status="blocked", summary="both done")
        return "reported"

    async def worker(request, call):
        sessions.append(request.session_id)
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    assert await run_request(rt) == "both done"
    known = agent_id(replies[0])
    assert replies[1].startswith("ERROR") and known in replies[1]
    assert replies[2].startswith("ERROR: there is no agent")
    assert agent_id(replies[3]) == known
    assert len(sessions) == 2 and len(set(sessions)) == 1
    assert "Agents you started: none." in prompts[0] and f"- {known}: worker, api (finished)" in prompts[1]


async def test_two_scopes_with_one_name_are_separate_and_a_finished_one_goes_on(department):
    replies, owner = [], []

    async def manager(request, call):
        p = request.prompt
        if is_new(request):
            replies.append(await call("delegate_scope", name="payments", task="part one"))
            return "delegated"
        if "reports done" in p and len(replies) == 1:
            await wait_closed(rt, agent_id(replies[0]))
            replies.append(await call("send_message", to=agent_id(replies[0]), text="add refunds"))
            return "asked for more"
        if "part done again" in p:
            replies.append(await call("delegate_scope", name="payments", task="part two"))
            return "delegated again"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        again = f"Agent {owner[0]} wrote:\n\nadd refunds" in p if owner else False
        if "gave you the scope" in p:
            owner.append(p.split("(agent ")[1].split(")")[0])
        await call(
            "finish", status="done", summary="part done again" if again else "part done" if "gave you the scope" in p else "all done"
        )
        return "done"

    rt, _ = make_runtime(department, {"manager": manager})
    assert await run_request(rt) == "all done"
    assert "It had finished, and now goes on with this" in replies[1]
    assert agent_id(replies[0]) != agent_id(replies[2])


async def test_the_limit_counts_open_agents_and_a_report_frees_one(department):
    edit_project(department, limits={"max_depth": 3, "max_reports": 1})
    replies = []

    async def manager(request, call):
        if is_new(request):
            replies.append(await call("assign_task", role="worker", task="one"))
            replies.append(await call("assign_task", role="worker", task="two"))
            replies.append(await call("assign_task", role="worker", task="more of one", agent=agent_id(replies[0])))
            return "assigned"
        if "(open)" in request.prompt:
            return "one task is still open"
        if len(replies) == 3:
            replies.append(await call("assign_task", role="worker", task="two"))
            return "assigned"
        await call("finish", status="blocked", summary="all done")
        return "reported"

    async def worker(request, call):
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    assert await run_request(rt) == "all done"
    assert [r.startswith("ERROR") for r in replies] == [False, True, False, False]


async def test_a_repeated_turn_is_told_so_and_sees_the_agents_it_started(department):
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        if len(prompts) == 1:
            await call("assign_task", role="worker", task="build", name="api")
            raise RuntimeError("the model API is down")
        await call("finish", status="blocked", summary="seen")
        return "reported"

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt, ["manager"]):
        req = await send_request(rt.backend, rt.names, "manager", "x")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert "that turn did not finish" not in prompts[0]
    assert "that turn did not finish" in prompts[1]
    assert "- worker-" in prompts[1] and ": worker, api (open)" in prompts[1]


async def test_a_task_that_could_not_be_sent_goes_out_later(department, monkeypatch):
    """Saved first, sent after: the manager carries on, and the task is neither lost nor started twice."""
    started, broken = [], [True]

    async def manager(request, call):
        if is_new(request):
            assert (await call("assign_task", role="worker", task="build")).startswith("Assigned")
            broken.clear()
            return "assigned"
        await call("finish", status="blocked", summary="built")
        return "reported"

    async def worker(request, call):
        started.append(request.session_id)
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    publish = rt.backend.bus.publish
    monkeypatch.setattr(rt.records, "unsent", partial(rt.records.unsent, older_than=0.1))

    async def flaky(subject, data):
        if broken and subject == rt.names.tasks("worker"):
            raise ConnectionError("no bus")
        await publish(subject, data)

    monkeypatch.setattr(rt.backend.bus, "publish", flaky)
    assert await run_request(rt) == "built"
    assert len(started) == 1


async def test_a_routed_result_keeps_the_task_open_until_the_next_role_reports(department):
    add_agent(department, "tester", "Tests work, for tests.")
    edit_project(department, routes=[{"from": "worker", "on": "done", "to": "tester"}])
    prompts, heard = [], asyncio.Event()

    async def manager(request, call):
        if is_new(request):
            await call("assign_task", role="worker", task="build", name="api")
            return "assigned"
        prompts.append(request.prompt)
        heard.set()
        if "tester reports" in request.prompt:
            await call("finish", status="blocked", summary="tested")
        return "noted"

    async def done(request, call):
        return await call("finish_task", status="done", summary="ok")

    async def tester(request, call):
        await heard.wait()  # still at work when the manager reads the worker's report
        return await done(request, call)

    rt, _ = make_runtime(department, {"manager": manager, "worker": done, "tester": tester})
    assert await run_request(rt) == "tested"
    first, last = prompts
    agents = [line for line in first.splitlines() if line.startswith("- ")]
    assert ["worker, api (finished)" in agents[0], "tester, api (open)" in agents[1]] == [True, True]
    assert "the result also went on to tester (agent tester-" in first
    assert "(open)" not in last
