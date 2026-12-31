"""Many agents at once (R64): the number holds, nobody works in another's files, and the plan's usage limit only pauses the work."""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest
from conftest import make_backend, make_runtime, read_remote_file
from test_agent_ids import edit_project, is_new
from test_flow import TIMEOUT
from test_worker_mail import address_of, manager_of, run_request

from vdept.channels.status import render
from vdept.channels.terminal import send_reply, send_request
from vdept.git import run
from vdept.harness.base import ToolError
from vdept.harness.scripted import LimitReached
from vdept.records.base import PERSON
from vdept.runtime.department import start
from vdept.runtime.tools import _files

PASS = {"problems": [], "suggestions": []}
DONE = "## Success criteria\n\n- [x] review: ok\n"


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, lock_seconds=2.0, ack_wait=2.0)
    yield b
    await b.close()


class AtOnce:
    """How many scripts are inside at the same time."""

    def __init__(self):
        self.now = self.most = 0

    @contextlib.contextmanager
    def __call__(self):
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            yield
        finally:
            self.now -= 1


def limits(department, **values) -> None:
    edit_project(department, limits=values)


@contextlib.asynccontextmanager
async def all_running(*runtimes, copies: int | None = None):
    stop = asyncio.Event()
    tasks = [task for rt in runtimes for task in start(rt, stop, copies=copies)]
    try:
        yield
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def until(check, seconds: float = TIMEOUT):
    """Ask again until there is an answer, and return it."""
    async with asyncio.timeout(seconds):
        while True:
            if found := await check():
                return found
            await asyncio.sleep(0.05)


async def until_most(count: AtOnce, number: int) -> None:
    async def is_reached() -> bool:
        return count.most >= number

    await until(is_reached)


async def until_done(rt, *request_ids: str) -> None:
    async def are_done() -> bool:
        return {await rt.records.request_status(request_id) for request_id in request_ids} == {"done"}

    await until(are_done)


async def said_to_person(rt, request_id: str) -> list[str]:
    return [m.text for m in await rt.records.messages([request_id]) if m.recipient == PERSON]


def a_manager(*assignments: dict):
    """Gives out these tasks, and finishes once each of them reported."""

    async def manager(request, call):
        if is_new(request):
            for assignment in assignments:
                await call("assign_task", role="worker", **assignment)
        elif request.prompt.count("(finished)") == len(assignments):
            await call("update_plan", markdown=DONE)
            await call("finish", status="done", summary=request.prompt)
        return "ok"

    return manager


async def test_the_number_holds_over_requests_and_machines(department, backend):
    limits(department, max_agents=4)
    everyone, workers, may_finish = AtOnce(), AtOnce(), asyncio.Event()
    plan = a_manager(*({"task": f"part {i}", "name": f"w{i}"} for i in range(3)))

    async def manager(request, call):
        with everyone():
            return await plan(request, call)

    async def worker(request, call):
        with everyone(), workers():
            await may_finish.wait()
            return await call("finish_task", status="done", summary="ok")

    machines = [make_runtime(department, {"manager": manager, "worker": worker}, backend)[0] for _ in range(2)]
    async with all_running(*machines):
        rt = machines[0]
        requests = [await send_request(backend, rt.names, "manager", "x") for _ in range(4)]
        await until_most(workers, 3)
        requests.append(await send_request(backend, rt.names, "manager", "x"))
        await until_most(everyone, 4)
        await asyncio.sleep(0.5)  # long enough for a fourth worker to start, if it could
        may_finish.set()
        await until_done(rt, *requests)
    assert everyone.most == 4 and workers.most == 3, "one place is left for managers"


async def test_one_manager_keeps_twenty_workers_busy(department, backend):
    limits(department, max_agents=21, max_reports=20)
    workers, may_finish = AtOnce(), asyncio.Event()

    async def worker(request, call):
        with workers():
            await may_finish.wait()
            return await call("finish_task", status="done", summary="ok")

    plan = a_manager(*({"task": f"part {i}", "name": f"w{i}"} for i in range(20)))
    rt, _ = make_runtime(department, {"manager": plan, "worker": worker}, backend)
    async with all_running(rt):
        request_id = await send_request(backend, rt.names, "manager", "x")
        await until_most(workers, 20)
        may_finish.set()
        await until_done(rt, request_id)


async def test_a_worker_that_waits_for_its_manager_gets_its_answer_while_tasks_queue(department, backend):
    limits(department, max_agents=2)
    replies, finished = [], []
    plan = a_manager(*({"task": f"part {i}", "name": f"w{i}"} for i in range(4)))

    async def manager(request, call):
        if "Blue or red?" in request.prompt:
            return await call("send_message", to=request.prompt.split("(agent ")[1].split(")")[0], text="Blue")
        return await plan(request, call)

    async def worker(request, call):
        if "part 0" in request.prompt:
            manager_id = request.prompt.split("Your manager's agent id: ")[1].rstrip(".")
            replies.append(await call("send_message", to=manager_id, text="Blue or red?", wait_minutes=1))
        finished.append(1)
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with all_running(rt):
        await until_done(rt, await send_request(backend, rt.names, "manager", "x"))
    assert "Blue" in replies[0] and len(finished) == 4


async def test_a_worker_that_waits_for_another_lets_it_work(department, backend):
    limits(department, max_agents=2)
    replies = []

    async def worker(request, call):
        if "Which port?" in request.prompt:
            return await call("finish_task", status="done", summary="Port 80")
        replies.append(await call("send_message", to="worker", text="Which port?", wait_minutes=1))
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": a_manager({"task": "Build it"}), "worker": worker}, backend)
    async with all_running(rt):
        await until_done(rt, await send_request(backend, rt.names, "manager", "x"))
    assert "Port 80" in replies[0]


async def test_two_requests_never_have_workers_in_the_same_files(department, backend, remotes):
    in_app, prompts = AtOnce(), []

    async def worker(request, call):
        prompts.append(request.prompt)
        folder = request.cwd / "repos" / "backend" / "app"
        with in_app():
            await asyncio.sleep(0.3)
            folder.mkdir(exist_ok=True)
            with (folder / "orders.txt").open("a") as file:
                file.write("one\n")
        return await call("finish_task", status="done", summary="ok")

    task = {"task": "Add a line", "repos": ["backend"]}
    seen = []
    first, second = a_manager({**task, "files": ["backend/app/orders.txt"]}), a_manager({**task, "files": ["repos/backend/app/"]})

    async def manager(request, call):
        seen.append(request.prompt)
        return await (first if "one" in request.prompt.split("\n\n")[1] or "w1" in request.prompt else second)(request, call)

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend)
    async with all_running(rt):
        ids = [await send_request(backend, rt.names, "manager", text) for text in ("one", "two")]
        await until(rt.records.files_in_use)
        ids.append(await send_request(backend, rt.names, "manager", "one"))
        await until_done(rt, *ids)
    assert in_app.most == 1 and len(prompts) == 3
    assert "The files of this task: backend/app" in prompts[0]
    assert any("Files that workers are in now" in prompt and "backend/app" in prompt for prompt in seen)


def test_the_files_of_a_task_have_one_form(department):
    rt, _ = make_runtime(department, {})
    turn = type("Turn", (), {"rt": rt})
    paths = ["repos/backend/app/", "backend/./app/x.py", "/shared", " backend/a.py "]
    assert _files(turn, "worker", ["backend"], paths) == ["backend/app", "backend/app/x.py", "shared", "backend/a.py"]
    for wrong in ("app/x.py", "", "backend/../shared", "context/plan.md"):
        with pytest.raises(ToolError, match="Start each path with one of: backend, shared"):
            _files(turn, "worker", ["backend"], [wrong])
    with pytest.raises(ToolError, match="Name the folder instead"):
        _files(turn, "worker", ["backend"], ["backend/app/*.py"])


def test_a_path_can_leave_out_the_repo_when_there_is_only_one(department):
    rt, _ = make_runtime(department, {})
    rt.project.shared_library = None
    turn = type("Turn", (), {"rt": rt})
    paths = ["app/x.py", "backend/app/y.py", "repos/backend/a.py"]
    assert _files(turn, "worker", ["backend"], paths) == ["backend/app/x.py", "backend/app/y.py", "backend/a.py"]
    for wrong in ("", "../shared", "context/plan.md"):
        with pytest.raises(ToolError, match="Start each path with one of: backend"):
            _files(turn, "worker", ["backend"], [wrong])


async def test_the_plans_limit_pauses_the_work_and_fails_nothing(department, backend, remotes):
    """It hits runs of managers and workers, and code reviews, in several requests at the same time."""
    limit_ends, refused, runs, is_reached = 0.0, [], [], asyncio.Event()
    names = [f"w{i}" for i in range(3)]

    def limited(who: str) -> None:
        if time.time() < limit_ends:
            refused.append(who)
            raise LimitReached(limit_ends)

    plan = a_manager(*({"task": f"write {name}", "repos": ["backend"], "name": name} for name in names))

    async def manager(request, call):
        limited("manager")
        return await plan(request, call)

    async def worker(request, call):
        runs.append(1)
        is_first = len(runs) == 1
        limited("worker")
        name = request.prompt.split("write ")[1].split("\n")[0]
        (request.cwd / "repos" / "backend" / f"{name}-{address_of(request)}.txt").write_text("x\n")
        if not is_first:
            await asyncio.wait_for(is_reached.wait(), TIMEOUT)
            limited("worker")
        return await call("finish_task", status="done", summary="ok")

    def review(question):
        nonlocal limit_ends
        if not limit_ends:  # the first worker's change reaches the limit, while the others are still at work
            limit_ends = time.time() + 1.5
            is_reached.set()
        limited("review")
        return PASS

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker}, backend, shortest_pause=0.3, longest_pause=0.6)
    harness.answers = review
    async with all_running(rt):
        ids = [await send_request(backend, rt.names, "manager", "x") for _ in range(2)]
        await until(rt.records.pause_ends_in)
        assert "Paused: the usage limit of the Claude plan is reached." in render(await rt.records.overview())
        await until_done(rt, *ids)
    assert {"review", "worker"} <= set(refused)
    tasks = [member.task for member in (await rt.records.overview()).members if member.agent.role == "worker"]
    assert [task.result for task in tasks if task.status != "done" or "The code review passed" not in task.result] == []
    assert len(tasks) == 6
    told = [text for request_id in ids for text in await said_to_person(rt, request_id)]
    assert len(told) == 1 and "The usage limit of the Claude plan is reached, so all agents are paused. It resets on" in told[0]


async def test_a_restart_during_the_pause_loses_no_work(department, backend, remotes):
    prompts, is_paused = [], asyncio.Event()

    async def finished_task():
        found = await backend.records.get_task(task.id)
        return found if found.is_finished else None

    async def worker(request, call):
        prompts.append(request.prompt)
        repo = request.cwd / "repos" / "backend"
        if len(prompts) == 1:
            (repo / "half.txt").write_text("half\n")
            is_paused.set()
            raise LimitReached(time.time() + 3600)
        assert (repo / "half.txt").exists(), "on the branch"
        return await call("finish_task", status="done", summary="nothing was left to do")

    scripts = {"manager": manager_of("Add half", repos=["backend"]), "worker": worker}
    first, _ = make_runtime(department, scripts, backend, longest_pause=2.0)
    async with all_running(first):
        await send_request(backend, first.names, "manager", "x")
        await asyncio.wait_for(is_paused.wait(), TIMEOUT)
        [task] = [m.task for m in (await first.records.overview()).members if m.agent.role == "worker"]
        branch = (await first.records.get_agent(task.agent_id)).branch
        await until(lambda: asyncio.to_thread(read_remote_file, remotes / "backend.git", branch, "half.txt"))
    second, _ = make_runtime(department, scripts, backend, longest_pause=2.0)
    async with all_running(second):
        task = await until(finished_task)
    assert "This workspace is new" in prompts[1] and "This workspace is new" not in prompts[0]
    assert task.status == "done" and "The code review passed" in task.result, "the pushed work counts as this task's change"
    assert read_remote_file(remotes / "backend.git", "main", "half.txt") == "half\n"


async def test_a_worker_whose_time_runs_out_while_its_manager_is_paused_goes_on(department, backend, remotes):
    limit_ends, runs = 0.0, []

    async def manager(request, call):
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it", repos=["backend"])
        if time.time() < limit_ends:
            raise LimitReached(limit_ends)
        if "Blue or red?" in request.prompt:
            return await call("send_message", to=request.prompt.split("(agent ")[1].split(")")[0], text="Blue")
        return await call("finish", status="blocked", summary=request.prompt)

    async def worker(request, call):
        nonlocal limit_ends
        runs.append(1)
        path = request.cwd / "repos" / "backend" / "color.txt"
        if len(runs) == 1:
            path.write_text("not committed\n")
            limit_ends = time.time() + 2.5
            await call(
                "send_message", to=request.prompt.split("Your manager's agent id: ")[1].rstrip("."), text="Blue or red?", wait_minutes=1
            )
        assert path.exists(), "the same workspace"
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend, shortest_pause=0.3, longest_pause=5.0)
    rt.agents["worker"].header.timeout_minutes = 1.5 / 60
    rt.agents["worker"].header.retries = 0
    summary = await run_request(rt)
    assert len(runs) == 2 and "worker reports done" in summary


async def test_a_wait_that_met_a_pause_says_so(department, backend):
    replies, paused_since = [], None

    async def worker(request, call):
        nonlocal paused_since
        for text in ("Blue or red?", "And the size?"):
            replies.append(await call("send_message", to="human", text=text, wait_minutes=0.005))
            paused_since = 0.1  # over again, but only just
        return await call("finish_task", status="done", summary="ok")

    async def pause_ends_in():
        return paused_since and -paused_since

    rt, _ = make_runtime(department, {"manager": manager_of("Build it"), "worker": worker}, backend)
    rt.records.pause_ends_in = pause_ends_in
    await run_request(rt)
    assert "or finish as blocked" in replies[0] and "Do not finish as blocked because of this" in replies[1]


async def test_a_worker_may_ask_or_answer_the_person_but_not_report_to_them(department, backend):
    replies = []

    async def worker(request, call):
        replies.append(await call("message_human", text="Half way there"))
        replies.append(await call("message_human", text="Blue or red?", expects_reply=True))
        await send_reply(backend, rt.names, rt.registry.managers(), address_of(request), "How long?")
        replies.append(await call("message_human", text="An hour"))
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager_of("Build it"), "worker": worker}, backend)
    await run_request(rt)
    assert "ERROR" in replies[0] and "finish_task summary" in replies[0]
    assert not any("ERROR" in reply for reply in replies[1:])


def test_vd_run_starts_as_many_workers_as_can_be_at_work(department):
    rt, _ = make_runtime(department, {})

    async def names(copies) -> list[str]:
        stop = asyncio.Event()
        tasks = start(rt, stop, copies=copies)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return sorted(task.get_name() for task in tasks)

    assert asyncio.run(names(None)) == ["manager-runner"] + ["worker-runner"] * 6
    assert asyncio.run(names(3)) == ["manager-runner"] * 3 + ["worker-runner"] * 3


async def test_after_a_pause_an_agent_hears_what_was_not_pushed(department, backend, remotes):
    """One repo is in the middle of a merge, and the other is on another branch."""
    prompts = []

    async def git(repo, *args, ok=True):
        result = await run(["git", "-c", "user.name=x", "-c", "user.email=x@example.invalid", *args], repo)
        assert result.ok is ok, result.output

    async def worker(request, call):
        prompts.append(request.prompt)
        backend_repo, shared = request.cwd / "repos" / "backend", request.cwd / "repos" / "shared"
        if len(prompts) == 1:
            await request.session.append({"session_id": request.session.id}, [{"type": "user", "message": {"content": request.prompt}}])
            await git(backend_repo, "branch", "other")
            for branch, text in (("other", "one\n"), ("-", "two\n")):
                await git(backend_repo, "checkout", "-q", branch)
                (backend_repo / "README.md").write_text(text)
                await git(backend_repo, "commit", "-qam", text)
            await git(backend_repo, "merge", "other", ok=False)
            await git(shared, "checkout", "-qb", "elsewhere")
            raise LimitReached(time.time() + 0.2)
        return await call("finish_task", status="blocked", summary="ok")

    scripts = {"manager": manager_of("Build it", repos=["backend"]), "worker": worker}
    rt, _ = make_runtime(department, scripts, backend, shortest_pause=0.2)
    await run_request(rt)
    assert "Build it" not in prompts[1] and "you go on now, in the same workspace" in prompts[1]
    assert "In repos/backend you were in the middle of a merge. Fix git's conflict marks first in: README.md." in prompts[1]
    assert "Your work in repos/shared is not on " in prompts[1]


async def test_a_worker_that_is_told_to_stop_finishes_its_task_and_starts_no_other(department, backend):
    """A cluster with less to do stops any copy, also one at work (R18)."""
    started, is_at_work, may_finish = [], asyncio.Event(), asyncio.Event()

    async def worker(request, call):
        started.append(request.prompt)
        is_at_work.set()
        await may_finish.wait()
        return await call("finish_task", status="done", summary="ok")

    plan = a_manager({"task": "part 1", "name": "w1"}, {"task": "part 2", "name": "w2"})
    rt, _ = make_runtime(department, {"manager": plan, "worker": worker}, backend)
    stop, stop_worker = asyncio.Event(), asyncio.Event()
    manager, [copy] = start(rt, stop, ["manager"]), start(rt, stop_worker, ["worker"])
    try:
        await send_request(backend, rt.names, "manager", "x")
        await asyncio.wait_for(is_at_work.wait(), TIMEOUT)
        stop_worker.set()
        assert not (await asyncio.wait([copy], timeout=0.5))[0], "it is still at work"
        may_finish.set()
        await asyncio.wait_for(copy, TIMEOUT)
        assert len(started) == 1
    finally:
        for task in [*manager, copy]:
            task.cancel()
        await asyncio.gather(*manager, copy, return_exceptions=True)
