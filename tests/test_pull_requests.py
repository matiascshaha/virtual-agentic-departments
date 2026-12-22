"""Each worker delivers its own change through its own pull request (R51)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from conftest import git, make_backend, make_runtime, read_remote_file
from test_agent_ids import is_new
from test_flow import TIMEOUT, collect_until_final, running, wait_closed
from test_follow_up import reports

from vdept.channels.status import render_request
from vdept.channels.terminal import is_final, send_request
from vdept.department.config import Repo
from vdept.git import Git, clone, run
from vdept.runtime.department import start

PASS = {"problems": [], "suggestions": []}
WRONG = {"problems": [{"kind": "quality", "what": "It leaks a lock.", "evidence": "a.txt:1"}], "suggestions": []}


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


async def until(check: Callable[[], object | Awaitable[object]]) -> object:
    async with asyncio.timeout(TIMEOUT):
        while True:
            found = check()
            if asyncio.iscoroutine(found):
                found = await found
            if found:
                return found
            await asyncio.sleep(0.05)


def department_of(department, manager, worker, backend, answers=PASS):
    rt, harness = make_runtime(department, {"manager": manager, "worker": worker}, backend, pulls_every=0.1)
    harness.answers = answers if callable(answers) else lambda question: answers
    return rt


def a_manager(turns: list, *names: str, log: list | None = None):
    """Gives one task per name, tries to finish each time it hears something, and ends its turn when it cannot yet."""

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            for name in names:
                await call("assign_task", role="worker", task=f"Write {name}.txt", repos=["backend"], name=name)
            criteria = "\n".join(f"- [ ] run backend: test -f {name}.txt" for name in names)
            return await call("update_plan", markdown=f"## Success criteria\n\n{criteria}\n")
        answer = await call("finish", status="done", summary="all of it is on main")
        if log is not None:
            log.append(answer)
        return answer

    return manager


async def a_worker(request, call):
    """Writes the file its first prompt names, uncommitted. On news from GitHub, it adds a line."""
    repo = request.cwd / "repos" / "backend"
    name = "a" if "Write a.txt" in request.prompt else "b" if "Write b.txt" in request.prompt else None
    if name:
        (repo / f"{name}.txt").write_text(f"{name}\n")
    else:
        [path] = [p for p in (repo / "a.txt", repo / "b.txt") if p.exists()][:1]
        path.write_text(path.read_text() + "fixed\n")
    return await call("finish_task", status="done", summary=f"wrote {name}", title=f"Write {name}")


async def member_named(rt, request_id: str, name: str):
    return next(m for m in (await rt.records.overview(request_id)).members if m.agent.name == name)


async def test_each_piece_gets_its_own_pull_request_and_the_request_ends_once_all_are_merged(department, remotes, on_github, backend):
    turns, log = [], []
    rt = department_of(department, a_manager(turns, "a", "b", log=log), a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a and b")
        await until(lambda: len(on_github.pulls) == 2 and len(log) == 2)
        assert all(answer.startswith("ERROR: You cannot finish as done") for answer in log), log
        assert read_remote_file(remotes / "backend.git", "main", "a.txt") is None, "nobody in the department merges"
        shown = render_request(await rt.records.overview(request_id))
        assert "Waiting to be merged on GitHub:\n  https://github.com/acme/backend/pull/" in shown

        first, second = on_github.pulls.values()
        assert {first["title"], second["title"]} == {"Write a", "Write b"} and first["head"]["ref"] != second["head"]["ref"]
        assert "The code review passed (try 1 of 3)." in first["body"] and request_id in first["body"]
        on_github.merge(first["number"])
        await until(lambda: len(log) == 3)
        assert f"was merged: {first['html_url']}" in turns[-1] and second["html_url"] in turns[-1].split("not merged yet:")[1]
        on_github.merge(second["number"])
        assert await reports(rt, request_id, 1) == ["all of it is on main"]
        await wait_closed(rt, (await rt.records.first_manager(request_id)).id)
    assert {read_remote_file(remotes / "backend.git", "main", f"{name}.txt") for name in "ab"} == {"a\n", "b\n"}
    assert "Waiting to be merged" not in render_request(await rt.records.overview(request_id))
    assert len(turns) == 5, "one per message: the request, two reports and two merges"


async def test_a_manager_cannot_finish_while_a_pull_request_of_its_team_is_open(department, remotes, on_github, backend):
    log = []

    async def manager(request, call):
        if is_new(request):
            await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        log.append(await call("finish", status="done", summary="done"))
        return "ended"

    rt = department_of(department, manager, a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: log)
        [pull] = on_github.pulls.values()
        assert "These pull requests are not merged yet" in log[0] and pull["html_url"] in log[0]
        on_github.merge(pull["number"])
        assert await reports(rt, request_id, 1) == ["done"]


async def test_a_finished_worker_fixes_what_is_found_with_its_memory(department, remotes, on_github, backend):
    working, turns = [], []

    async def worker(request, call):
        working.append(request)
        on_github.checks.clear()
        if len(working) == 3:
            thread = request.prompt.split("(thread ")[1].split(")")[0]
            url = next(iter(on_github.pulls.values()))["html_url"]
            assert await call("answer_on_pull_request", url=url, thread=thread, text="It is on purpose") == "Answered."
            assert "is not a thread you were told about" in await call("answer_on_pull_request", url=url, thread="T999", text="x")
            assert "is not a pull request of yours" in await call(
                "answer_on_pull_request", url="https://github.com/acme/x/pull/1", text="x"
            )
            return await call("finish_task", status="done", summary="answered")
        return await a_worker(request, call)

    rt = department_of(department, a_manager(turns, "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        number, before = pull["number"], pull["head"]["sha"]
        on_github.add_check("test", "FAILURE")
        await until(lambda: on_github.fresh(pull)["head"]["sha"] != before)
        thread = on_github.add_thread(number, "reviewer[bot]", "Why this name?", path="a.txt")
        await until(lambda: len(thread["comments"]["nodes"]) == 2)
        await asyncio.sleep(0.5)
        assert len(working) == 3, "each piece of news is told once, and its own answer is not news"
        on_github.merge(number)
        await reports(rt, request_id, 1)
    assert "These checks fail on GitHub: CI (push) / test" in working[1].prompt and pull["html_url"] in working[1].prompt
    assert "reviewer[bot]: Why this name?" in working[2].prompt
    assert len({request.session_id for request in working}) == 1
    assert len(on_github.pulls) == 1 and read_remote_file(remotes / "backend.git", "main", "a.txt") == "a\nfixed\n"


async def test_a_conflict_with_main_is_told_to_the_worker_that_built_it(department, remotes, on_github, backend, tmp_path):
    prompts = []

    async def worker(request, call):
        prompts.append(request.prompt)
        repo = request.cwd / "repos" / "backend"
        if len(prompts) > 1:
            assert not (await run(["git", "merge", "origin/main"], repo)).ok
            (repo / "a.txt").write_text("both\n")
            return await call("finish_task", status="done", summary="merged main in")
        return await a_worker(request, call)

    rt = department_of(department, a_manager([], "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: rt.records.pulls(request_id))
        change_main(remotes, tmp_path, "a.txt", "theirs\n")
        await until(lambda: on_github.merged_tree(on_github.fresh(pull)))
        assert "It conflicts with main" in prompts[1]
        on_github.merge(pull["number"])
        await reports(rt, request_id, 1)
    assert read_remote_file(remotes / "backend.git", "main", "a.txt") == "both\n"


def change_main(remotes, tmp_path, name: str, text: str) -> None:
    other = tmp_path / f"other-{name}"
    git(tmp_path, "clone", "-q", str(remotes / "backend.git"), str(other))
    (other / name).write_text(text)
    git(other, "add", "-A")
    git(other, "-c", "user.name=x", "-c", "user.email=x@example.invalid", "commit", "-qm", name)
    git(other, "push", "-q", "origin", "HEAD:main")


async def test_after_three_fixes_that_did_not_help_the_manager_hears_that_it_is_stuck(department, remotes, on_github, backend):
    working, turns = [], []

    async def worker(request, call):
        working.append(request)
        return await a_worker(request, call)

    on_github.add_check("test", "FAILURE")
    rt = department_of(department, a_manager(turns, "a"), worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: any("is stuck" in turn for turn in turns))
        await asyncio.sleep(0.5)
    assert len(working) == 4, "the change and three fixes"
    [stuck] = [turn for turn in turns if "is stuck" in turn]
    assert "The pull request of worker-" in stuck and "CI (push) / test" in stuck


async def test_a_change_that_stops_passing_makes_its_pull_request_a_draft_until_it_passes_again(department, remotes, on_github, backend):
    answers, turns = [PASS], []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        if len(turns) == 2:
            answers[0] = WRONG
            worker = (await rt.records.overview()).members[1].agent.id
            return await call("assign_task", role="worker", task="Add more", repos=["backend"], agent=worker)
        if len(turns) == 3:
            answers[0] = PASS
            worker = (await rt.records.overview()).members[1].agent.id
            return await call("assign_task", role="worker", task="Add even more", repos=["backend"], agent=worker)
        return "waiting"

    rt = department_of(department, manager, a_worker, backend, answers=lambda question: answers[0])
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: len(turns) == 3)
        assert "worker reports blocked" in turns[2] and "It leaks a lock." in turns[2] and "you decide" in turns[2]
        await until(lambda: len(turns) == 4)
    [pull] = on_github.pulls.values()
    assert "has the new work" in turns[3] and not pull["draft"]


async def test_a_blocked_change_is_a_draft_and_the_manager_can_let_it_through(department, remotes, on_github, backend):
    turns, seen = [], []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        if "worker reports blocked" in request.prompt:
            seen.append(dict(on_github.pulls))
            worker = (await rt.records.overview()).members[1].agent.id
            seen.append(await call("open_pull_request", repo="backend", title="Write a", summary="Good enough", agent=worker))
        return "waiting"

    rt = department_of(department, manager, a_worker, backend, answers=WRONG)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: len(seen) == 2)
    assert seen[0] == {}, "no pull request opens by itself for a change that did not pass"
    [pull] = on_github.pulls.values()
    assert pull["html_url"] in seen[1] and "It leaks a lock." in pull["body"] and "decided to open this" in pull["body"]


async def test_unfinished_work_on_an_open_pull_request_cannot_be_merged(department, remotes, on_github, backend):
    working = []

    async def worker(request, call):
        working.append(request)
        if len(working) == 1:
            return await a_worker(request, call)
        (request.cwd / "repos" / "backend" / "half.txt").write_text("half\n")
        return await call("finish_task", status="blocked", summary="Which table?")

    turns = []
    rt = department_of(department, a_manager(turns, "a"), worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: len(turns) == 2)
        on_github.say(pull["number"], "ana", "Also save it")
        await until(lambda: any("Which table?" in turn for turn in turns))
    assert "ana wrote: Also save it" in working[1].prompt
    assert pull["draft"] and read_remote_file(remotes / "backend.git", pull["head"]["ref"], "half.txt") == "half\n"


@pytest.mark.parametrize("status", ["done", "blocked"])
async def test_work_reaches_its_branch_when_github_does_not_answer(department, remotes, on_github, status):
    """The workspace is deleted after the task, so what is not pushed is lost."""
    on_github.is_down = True
    turns = []

    async def worker(request, call):
        (request.cwd / "repos" / "backend" / "a.txt").write_text("a\n")
        return await call("finish_task", status=status, summary="wrote a")

    rt = department_of(department, a_manager(turns, "a"), worker, await make_backend(None, "memory"))
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: len(turns) == 2)
        branch = (await member_named(rt, request_id, "a")).agent.branch
    assert read_remote_file(remotes / "backend.git", branch, "a.txt") == "a\n"
    assert "blocked" in turns[1] and ("GitHub does not answer" in turns[1]) == (status == "done")


async def test_only_what_is_new_since_the_last_pass_is_reviewed(department, remotes, on_github, backend, tmp_path):
    asked = []

    def answer(question):
        asked.append(question.prompt)
        return PASS

    turns = []
    rt = department_of(department, a_manager(turns, "a"), a_worker, backend, answers=answer)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: len(turns) == 2)
        change_main(remotes, tmp_path, "later.txt", "somebody else's\n")
        on_github.say(pull["number"], "ana", "Add a line")
        await until(lambda: len(asked) == 2)
        await until(lambda: read_remote_file(remotes / "backend.git", pull["head"]["ref"], "later.txt"))
        on_github.merge(pull["number"], squash=True)
        await reports(rt, request_id, 1)
    diff = asked[1].split("<diff>")[1].split("</diff>")[0]
    assert "+fixed" in diff and "+a\n" not in diff and "somebody else's" not in diff


async def test_a_pull_request_closed_without_merging_goes_to_the_manager(department, remotes, on_github, backend):
    turns = []
    rt = department_of(department, a_manager(turns, "a"), a_worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: len(turns) == 2)
        on_github.close(pull["number"])
        await until(lambda: len(turns) == 3)
    assert "was closed without being merged" in turns[2] and pull["html_url"] in turns[2]


async def test_a_managers_own_change_is_reviewed_before_its_pull_request_opens(department, remotes, on_github, backend):
    log, verdicts = [], [WRONG, PASS]

    async def manager(request, call):
        repo = request.cwd / "repos" / "backend"
        if is_new(request):
            await call("update_plan", markdown="## Success criteria\n\n- [ ] run backend: test -f notes.txt\n")
            log.append(await call("open_pull_request", repo="backend", title="Nothing", summary="x"))
            (repo / "notes.txt").write_text("one\n")
            for text in ("one\n", "two\n"):
                (repo / "notes.txt").write_text(text)
                log.append(await call("open_pull_request", repo="backend", title="Add notes", summary="Adds notes.txt"))
        else:
            assert (repo / "notes.txt").exists(), "main, once it is merged"
        log.append(await call("finish", status="done", summary="notes are there"))
        return "ok"

    rt = department_of(department, manager, a_worker, backend, answers=lambda question: verdicts.pop(0))
    async with running(rt, ["manager"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "Add notes")
        await until(lambda: len(log) == 4)
        [pull] = on_github.pulls.values()
        on_github.merge(pull["number"])
        assert await reports(rt, request_id, 1) == ["notes are there"]
    assert "there is no change of yours" in log[0]
    assert "It leaks a lock." in log[1] and "call open_pull_request again" in log[1]
    assert "is open. It is not merged yet" in log[2] and log[3].startswith("ERROR")
    [member] = (await rt.records.overview(request_id)).members
    assert [run.result for run in member.runs if run.about == "code review"] == ["blocked", "done"]


async def test_a_conflict_is_found_before_the_change_is_delivered(department, remotes, tmp_path):
    """Main moves on while the worker works, and again while its change is reviewed. The repo is not on GitHub."""
    prompts, asked = [], []

    async def worker(request, call):
        prompts.append(request.prompt)
        repo = request.cwd / "repos" / "backend"
        if len(prompts) == 1:
            change_main(remotes, tmp_path, "one.txt", "theirs\n")
            (repo / "one.txt").write_text("ours\n")
            (repo / "two.txt").write_text("ours\n")
        else:
            assert not (await run(["git", "merge", "origin/main"], repo)).ok
            (repo / ("one.txt" if len(prompts) == 2 else "two.txt")).write_text("both\n")
        return await call("finish_task", status="done", summary="ok")

    def answer(question):
        asked.append(question)
        if len(asked) == 1:
            change_main(remotes, tmp_path, "two.txt", "theirs\n")
        return PASS

    async def manager(request, call):
        if is_new(request):
            await call("update_plan", markdown="## Success criteria\n\n- [ ] run backend: grep -q both one.txt two.txt\n")
            return await call("assign_task", role="worker", task="Write them", repos=["backend"])
        return await call("finish", status="done", summary="both")

    rt, harness = make_runtime(department, {"manager": manager, "worker": worker})
    harness.answers = answer
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, request_id), TIMEOUT)
    assert is_final(seen[-1]) and len(prompts) == 3 and len(asked) == 2
    assert "conflicts with main" in prompts[1] and "one.txt" in prompts[1] and "two.txt" not in prompts[1]
    assert "conflicts with main" in prompts[2] and "two.txt" in prompts[2] and "one.txt" not in prompts[2]


async def test_two_copies_of_every_role_in_one_process(department):
    """The copy that does not get a manager's lock leaves the other one's folder alone."""

    async def manager(request, call):
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        return await call("finish", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager})
    stop = asyncio.Event()
    tasks = start(rt, stop, copies=2)
    try:
        for _ in range(3):
            request_id = await send_request(rt.backend, rt.names, "manager", "x")
            assert is_final((await asyncio.wait_for(collect_until_final(rt, request_id), TIMEOUT))[-1])
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_a_branch_whose_work_was_squashed_starts_again_from_main(department, remotes, tmp_path):
    repo = Repo(name="backend", url=str(remotes / "backend.git"))
    first: Git = await clone(repo, tmp_path / "one", "worker")
    await first.checkout_branch("req-1/a", "main")
    (first.path / "a.txt").write_text("a\n")
    await first.commit_all("a")
    await first.push("req-1/a")
    merged = await first.commit_at("HEAD")
    change_main(remotes, tmp_path, "a.txt", "squashed, and then changed by somebody\n")

    again = await clone(repo, tmp_path / "two", "worker")
    await again.checkout_branch("req-1/a", "main", {merged})
    assert (again.path / "a.txt").read_text() == "squashed, and then changed by somebody\n"
    (again.path / "b.txt").write_text("b\n")
    await again.commit_all("b")
    assert (await again("push", "origin", "req-1/a", check=False)).ok, "without a force-push"
    assert (await again("diff", "--name-only", "origin/main...HEAD")).output.split() == ["b.txt"]
