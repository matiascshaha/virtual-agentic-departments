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
from vdept.channels.terminal import is_final, send_reply, send_request
from vdept.department.config import Repo
from vdept.git import Git, clone, run
from vdept.runtime import tools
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
        on_github.add_check("test", "SUCCESS")
        await asyncio.sleep(0.5)
        [known] = await rt.records.pulls(request_id)
        assert known.failed_rounds == 2, "its own answer does not start the count again, or two bots could go on forever"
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
    turns, log = [], []
    rt = department_of(department, a_manager(turns, "a", log=log), a_worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: log)  # finish has looked at GitHub, or it would be the one to tell the manager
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


async def test_work_that_was_pushed_without_a_pull_request_is_handed_in_by_the_next_task(department, remotes, on_github, backend):
    """The first task ended as blocked, so nothing opened its pull request. The next one finds nothing left to do."""
    turns, working = [], []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        if len(turns) == 2:
            worker = (await rt.records.overview()).members[1].agent.id
            return await call("assign_task", role="worker", task="It is fine as it is", repos=["backend"], agent=worker)
        return "waiting"

    async def worker(request, call):
        working.append(request)
        if len(working) == 1:
            (request.cwd / "repos" / "backend" / "a.txt").write_text("a\n")
            return await call("finish_task", status="blocked", summary="Is this the right file?")
        return await call("finish_task", status="done", summary="it was there already", title="Write a")

    rt = department_of(department, manager, worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: len(turns) == 3)
    [pull] = on_github.pulls.values()
    assert "worker reports done" in turns[2] and "The code review passed" in turns[2] and pull["html_url"] in turns[2]


async def test_work_that_a_failed_try_pushed_itself_is_handed_in_by_the_next_try(department, remotes, on_github, backend):
    turns, working = [], []

    async def worker(request, call):
        working.append(request)
        repo = request.cwd / "repos" / "backend"
        if len(working) == 1:
            (repo / "a.txt").write_text("a\n")
            for command in (["add", "-A"], ["commit", "-qm", "a"], ["push", "-q", "origin", "HEAD"]):
                result = await run(["git", *command], repo, request.env)
                assert result.ok, result.output
            raise RuntimeError("Claude cannot be reached")
        assert (repo / "a.txt").exists()
        return await call("finish_task", status="done", summary="it was there already", title="Write a")

    rt = department_of(department, a_manager(turns, "a"), worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: len(turns) == 2)
    [pull] = on_github.pulls.values()
    assert "worker reports done" in turns[1] and pull["html_url"] in turns[1]


async def test_an_answer_does_not_hand_in_unfinished_work_but_says_that_it_is_there(department, remotes, on_github, backend):
    turns, working = [], []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        if len(turns) == 2:
            worker = (await rt.records.overview()).members[1].agent.id
            return await call("send_message", to=worker, text="How far are you?")
        return "waiting"

    async def worker(request, call):
        working.append(request)
        if len(working) == 1:
            (request.cwd / "repos" / "backend" / "a.txt").write_text("half\n")
            return await call("finish_task", status="blocked", summary="Which table?")
        return await call("finish_task", status="done", summary="Half of it is there")

    rt = department_of(department, manager, worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: len(turns) == 3)
        branch = (await member_named(rt, request_id, "a")).agent.branch
    assert not on_github.pulls
    assert "Half of it is there" in turns[2] and f"repos/backend: {branch} has work that is not handed in" in turns[2]


async def test_a_merge_while_the_manager_finishes_is_still_checked_on_main(department, remotes, on_github, backend, monkeypatch):
    """Main is right without the change, and the change breaks it. It is merged just after the criteria ran."""
    log, check = [], tools.check_criteria

    async def check_and_then_somebody_merges(turn):
        found = await check(turn)
        for pull in on_github.pulls.values():
            if pull["state"] == "open":
                on_github.merge(pull["number"])
        return found

    async def manager(request, call):
        if is_new(request):
            await call("update_plan", markdown="## Success criteria\n\n- [ ] run backend: test ! -f a.txt\n")
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        log.append(await call("finish", status="done", summary="done"))
        return "ended"

    monkeypatch.setattr(tools, "check_criteria", check_and_then_somebody_merges)
    rt = department_of(department, manager, a_worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: log)
    assert log[0].startswith("ERROR") and "These pull requests are not merged yet" in log[0]


async def test_a_manager_that_finishes_hears_that_a_pull_request_was_closed(department, remotes, on_github, backend):
    """Somebody closes it, and the manager calls finish before VD looks at GitHub again."""
    log = []

    async def manager(request, call):
        if is_new(request):
            await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a")
        [pull] = on_github.pulls.values()
        on_github.close(pull["number"])
        for _ in range(2):
            log.append(await call("finish", status="done", summary="done without it"))
        return "ended"

    rt, _ = make_runtime(department, {"manager": manager, "worker": a_worker}, backend, pulls_every=TIMEOUT)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        assert await reports(rt, request_id, 1) == ["done without it"]
    [pull] = on_github.pulls.values()
    assert log[0].startswith("ERROR") and "closed without being merged" in log[0] and pull["html_url"] in log[0]
    assert log[1].startswith("Reported done"), "it is told once, and then the manager decides"


async def test_a_managers_own_change_has_a_limit_of_fixes_until_the_person_answers(department, remotes, on_github, backend):
    turns, log = [], []

    async def manager(request, call):
        turns.append(request.prompt)
        with (request.cwd / "repos" / "backend" / "notes.txt").open("a") as notes:
            notes.write(f"{len(turns)}\n")
        log.append(await call("open_pull_request", repo="backend", title="Add notes", summary="Adds notes.txt"))
        if "is stuck" in request.prompt:
            await call("message_human", text="It keeps failing. What now?", expects_reply=True)
        return "ended"

    on_github.add_check("test", "FAILURE")
    rt = department_of(department, manager, a_worker, backend)
    async with running(rt, ["manager"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "Add notes")
        await until(lambda: len(log) == 5)
        await asyncio.sleep(0.5)
        assert len(turns) == 5, "the change, three fixes, and the news that it is stuck"
        assert all("is open" in answer or "has the new work" in answer for answer in log[:4]), log
        assert "Your own pull request is stuck" in turns[4] and "CI (push) / test" in turns[4]
        assert log[4].startswith("ERROR") and "ask the person" in log[4]

        manager_id = (await rt.records.first_manager(request_id)).id
        await send_reply(rt.backend, rt.names, rt.registry.managers(), manager_id, "Try it once more")
        await until(lambda: len(log) == 7)
        await asyncio.sleep(0.5)
    assert "has the new work" in log[5] and "is stuck" in turns[6] and log[6].startswith("ERROR"), "one more fix for each answer"
    assert len(turns) == 7


async def test_a_manager_that_does_nothing_about_its_stuck_pull_request_is_woken(department, remotes, on_github, backend):
    turns = []

    async def manager(request, call):
        turns.append(request.prompt)
        if "is stuck" not in request.prompt and "nothing is coming" not in request.prompt:
            with (request.cwd / "repos" / "backend" / "notes.txt").open("a") as notes:
                notes.write(f"{len(turns)}\n")
            await call("open_pull_request", repo="backend", title="Add notes", summary="Adds notes.txt")
        return "ended"

    on_github.add_check("test", "FAILURE")
    rt = department_of(department, manager, a_worker, backend)
    async with running(rt, ["manager"]):
        await send_request(rt.backend, rt.names, "manager", "Add notes")
        await until(lambda: any("nothing is coming" in turn for turn in turns))
    assert "is stuck" in turns[4] and "nothing is coming" in turns[5]


@pytest.mark.parametrize("is_merged", [True, False])
async def test_a_manager_below_another_one_hears_about_its_own_pull_request(department, remotes, on_github, backend, is_merged):
    above, below = [], []

    async def manager(request, call):
        if "gave you the scope" not in request.prompt and not below:
            above.append(request.prompt)
            await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
            return await call("delegate_scope", name="notes", task="Add notes.txt")
        if "gave you the scope" in request.prompt or "Your own pull request" in request.prompt:
            below.append(request.prompt)
            if len(below) == 1:
                (request.cwd / "repos" / "backend" / "notes.txt").write_text("one\n")
                await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
                await call("open_pull_request", repo="backend", title="Add notes", summary="Adds notes.txt")
            return await call("finish", status="done", summary="notes")
        above.append(request.prompt)
        return await call("finish", status="done", summary="all of it")

    rt = department_of(department, manager, a_worker, backend)
    async with running(rt, ["manager"]):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        [pull] = await until(lambda: list(on_github.pulls.values()))
        await until(lambda: rt.records.pulls(request_id))
        await asyncio.sleep(0.5)
        (on_github.merge if is_merged else on_github.close)(pull["number"])
        assert await reports(rt, request_id, 1) == ["all of it"]
    assert len(below) == 2 and ("was merged" if is_merged else "was closed without being merged") in below[1]
    assert len(above) == 2 and "manager reports done" in above[1], "the manager above hears only the result"
