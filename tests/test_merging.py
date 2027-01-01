"""VD merges its own pull requests (R40)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import add_reviewer, git, make_backend, read_remote_file
from fake_github import REVIEWER_APP
from test_agent_ids import edit_project, is_new
from test_backlog import told, turn_on
from test_code_review import push_to_main
from test_flow import running
from test_follow_up import reports
from test_pull_requests import PASS, WRONG, a_manager, a_worker, change_main, department_of, until

from vdept.channels.terminal import send_request
from vdept.git import run
from vdept.github import FROM_REVIEWER
from vdept.records.base import FOR_PERSON
from vdept.reviewer.gate import UNFINISHED
from vdept.runtime import merging
from vdept.runtime.backlog import waits_for

FAILED = ("FAILURE", "1 open thread(s): fix each one, or reply with a reason")
PASSED, APPROVED = ("SUCCESS", "Reviewed, nothing open"), ("SUCCESS", "No person has to approve")
FINDING = f"A bug\n\n{FROM_REVIEWER}"
REFUSED = "gh: Pull Request is not mergeable (HTTP 405)"


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


@pytest.fixture
def vd_merges(department, remotes, on_github):
    edit_project(department, merged_by="vd")
    push_to_main(remotes / "backend.git", {"scripts/check.sh": "exit 0\n"})
    return on_github


def on_main(remotes, name: str) -> str | None:
    return read_remote_file(remotes / "backend.git", "main", name)


async def left_to_person(rt, request_id: str) -> bool:
    return any(FOR_PERSON in pull.told for pull in await rt.records.pulls(request_id))


async def test_a_request_ends_without_a_person_who_merges(department, remotes, vd_merges, backend):
    rt = department_of(department, a_manager([], "a", "b"), a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a and b")
        assert await reports(rt, request_id, 1) == ["all of it is on main"]
    assert (on_main(remotes, "a.txt"), on_main(remotes, "b.txt")) == ("a\n", "b\n")
    assert sorted(vd_merges.merge_tries) == sorted(vd_merges.pulls), "each is merged once"


async def test_a_repo_without_checks_gets_them_before_anything_is_merged(department, remotes, on_github, backend):
    edit_project(department, merged_by="vd")
    runs = []

    async def worker(request, call):
        runs.append(request.prompt)
        script = request.cwd / "repos" / "backend" / "scripts" / "check.sh"
        if "Add it: it has to run all of the repo's" in request.prompt:
            script.parent.mkdir()
            script.write_text("test -f a.txt\n")
            return await call("finish_task", status="done", summary="added the checks")
        return await a_worker(request, call)

    rt = department_of(department, a_manager([], "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await reports(rt, request_id, 1)
    [pull] = on_github.pulls.values()
    assert len(runs) == 2 and "scripts/check.sh (from this change, main has none) passed" in pull["body"]
    assert on_main(remotes, "scripts/check.sh") == "test -f a.txt\n"


async def test_a_change_that_never_gets_checks_is_left_to_the_person(department, remotes, on_github, backend):
    edit_project(department, merged_by="vd")
    rt = department_of(department, a_manager([], "a"), a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: blocked(rt, request_id))
    assert not on_github.pulls and not on_github.merge_tries


async def blocked(rt, request_id: str) -> bool:
    return any(m.agent.role == "worker" and m.agent.status == "blocked" for m in (await rt.records.overview(request_id)).members)


async def test_the_person_merges_unless_the_department_says_otherwise(department, remotes, on_github, backend):
    rt = department_of(department, a_manager([], "a"), a_worker, backend)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: on_github.pulls)
        await asyncio.sleep(1)
    assert not on_github.merge_tries


async def test_it_waits_for_the_checks_on_github_and_for_the_fix_of_a_failed_one(department, remotes, vd_merges, backend):
    fixing, fixed = asyncio.Event(), asyncio.Event()

    async def worker(request, call):
        if "These checks fail" in request.prompt:
            vd_merges.checks.clear()  # as if it passed after all, while the worker still changes things
            fixing.set()
            await fixed.wait()
        return await a_worker(request, call)

    vd_merges.add_check("test", None)
    rt = department_of(department, a_manager([], "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: vd_merges.pulls)
        await asyncio.sleep(0.7)
        assert not vd_merges.merge_tries, "a check is still running"
        vd_merges.checks.clear()
        vd_merges.add_check("test", "FAILURE")
        await until(fixing.is_set)
        await asyncio.sleep(0.7)
        assert not vd_merges.merge_tries, "its author is at work on it"
        fixed.set()
        await reports(rt, request_id, 1)
    assert on_main(remotes, "a.txt") == "a\nfixed\n"


async def test_a_finding_that_its_reviewer_calls_fixed_does_not_hold_the_merge(department, remotes, vd_merges, backend):
    """GitHub still shows the thread as unresolved, because the reviewer may not resolve it."""
    working = []

    async def worker(request, call):
        working.append(request.prompt)
        return await a_worker(request, call)

    vd_merges.add_check("test", None)
    rt = department_of(department, a_manager([], "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(vd_merges.pulls.values()))
        thread = vd_merges.add_thread(pull["number"], "reviewer[bot]", "A bug", path="a.txt")
        await until(lambda: len(working) == 2)
        thread["comments"]["nodes"].append(vd_merges.comment("reviewer[bot]", "Fixed in abc1234.", "", None))
        await asyncio.sleep(0.5)
        [known] = await rt.records.pulls(request_id)
        assert known.failed_rounds == 1
        vd_merges.checks.clear()
        vd_merges.add_check("test", "SUCCESS")
        await reports(rt, request_id, 1)
        [known] = await rt.records.pulls(request_id)
        assert known.failed_rounds == 0, "what was fixed starts the count again"
    assert len(working) == 2 and "A bug" in working[1], "it hears about the finding, and not that it is fixed"
    assert on_main(remotes, "a.txt") == "a\nfixed\n"


# With a reviewer (R40)


@pytest.fixture
def reviewed(department, vd_merges):
    add_reviewer(department)
    edit_project(department, pull_reviews={"app_id": REVIEWER_APP, "accounts": ["Acme"]})
    return vd_merges


async def test_it_waits_for_the_reviewer_and_the_worker_fixes_what_it_finds(department, remotes, reviewed, backend):
    working = []

    async def worker(request, call):
        working.append(request.prompt)
        reviewed.reviewer_says((None, "Reviewing the newest commit"))
        return await a_worker(request, call)

    rt = department_of(department, a_manager([], "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(reviewed.pulls.values()))
        reviewed.reviewer_says(None)
        reviewed.add_check("vd/review", "SUCCESS")
        reviewed.add_check("vd/approval", "SUCCESS")
        await asyncio.sleep(0.5)
        assert not reviewed.merge_tries, "nobody else can pass it, such as a job of the repo with the same name"
        reviewed.checks.clear()
        thread = reviewed.add_thread(pull["number"], "acme-reviewer[bot]", FINDING, path="a.txt")
        reviewed.reviewer_says(FAILED)
        await until(lambda: len(working) == 2)
        await asyncio.sleep(0.5)
        assert len(working) == 2, "the finding is not told again while the reviewer looks at the fix"
        reviewed.reviewer_says(FAILED)
        await until(lambda: len(working) == 3)
        thread["comments"]["nodes"].append(reviewed.comment("acme-reviewer[bot]", "Fixed in abc1234.", "", None))
        await asyncio.sleep(0.5)
        [known] = await rt.records.pulls(request_id)
        assert not reviewed.merge_tries and known.failed_rounds == 2, "only the reviewer's pass ends the count"
        reviewed.reviewer_says(PASSED, APPROVED)
        await reports(rt, request_id, 1)
        [known] = await rt.records.pulls(request_id)
        assert known.failed_rounds == 0
    assert all("A bug" in prompt for prompt in working[1:]) and len(working) == 3
    assert on_main(remotes, "a.txt") == "a\nfixed\nfixed\n"


@pytest.mark.parametrize(
    "review, approval, why",
    [
        (("SUCCESS", "Reviewed, nothing open"), (None, "0 of 1 approvals"), "its risk asks for a person (0 of 1 approvals)"),
        (("FAILURE", UNFINISHED), (None, ""), "the reviewer could not finish its review"),
        (None, (None, ""), "the reviewer did not start on it"),
        ((None, "Reviewing the newest commit"), (None, ""), "Its check says: Reviewing the newest commit"),
        ((None, "Waiting for the usage limit of the Claude plan"), (None, ""), "Its check says: Waiting for the usage limit"),
        (("SUCCESS", "Reviewed, nothing open"), ("FAILURE", "Changes requested by x"), "Its check says: Changes requested by x"),
    ],
)
@pytest.mark.parametrize("has_finding", [False, True])  # one from an earlier commit, which nobody has called fixed yet
async def test_what_the_reviewer_did_not_pass_alone_is_for_the_person(
    department, remotes, reviewed, monkeypatch, review, approval, why, has_finding
):
    monkeypatch.setattr(merging, "LONGEST_WAIT", 1)
    monkeypatch.setattr(merging, "LONGEST_LIMIT", 1)
    turns, working = [], []

    async def worker(request, call):
        working.append(request.prompt)
        return await a_worker(request, call)

    reviewed.reviewer_says(review, approval)
    if has_finding:
        reviewed.add_thread(2, "acme-reviewer[bot]", FINDING, path="a.txt")  # the number that the pull request will get
    rt = department_of(department, a_manager(turns, "a"), worker, None)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: any(why in turn for turn in turns))
        await asyncio.sleep(0.5)
    assert not reviewed.merge_tries and sum(why in turn for turn in turns) == 1 and len(working) == 1
    assert not has_finding or list(reviewed.pulls) == [2]


async def test_it_waits_as_long_as_the_claude_plan_is_at_its_limit(department, remotes, reviewed, monkeypatch):
    monkeypatch.setattr(merging, "LONGEST_WAIT", 2)
    rt = department_of(department, a_manager([], "a"), a_worker, None)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: reviewed.pulls)
        reviewed.reviewer_says((None, "Reviewing the newest commit"))
        await asyncio.sleep(0.5)
        reviewed.reviewer_says((None, "Waiting for the usage limit of the Claude plan"))
        await asyncio.sleep(2.5)
        assert not reviewed.merge_tries and not await left_to_person(rt, request_id)
        reviewed.reviewer_says((None, "Reviewing the newest commit"))
        await asyncio.sleep(0.8)
        assert not await left_to_person(rt, request_id), "the time at the limit does not count"
        reviewed.reviewer_says(PASSED, APPROVED)
        await reports(rt, request_id, 1)


async def test_what_another_bot_says_is_told_at_once_also_where_the_reviewer_never_looks(department, remotes, reviewed):
    working = []

    async def worker(request, call):
        working.append(request.prompt)
        return await a_worker(request, call)

    rt = department_of(department, a_manager([], "a"), worker, None)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(reviewed.pulls.values()))
        thread = reviewed.add_thread(pull["number"], "copilot[bot]", "A bug", path="a.txt")
        await until(lambda: len(working) == 2)
        thread["isResolved"] = True
        reviewed.add_check("test", "SUCCESS")
        await until(lambda: no_failed_rounds(rt, request_id))
    assert "copilot[bot]: A bug" in working[1]


async def no_failed_rounds(rt, request_id: str) -> bool:
    return [pull.failed_rounds for pull in await rt.records.pulls(request_id)] == [0]


async def test_an_account_that_the_reviewer_does_not_cover_does_not_wait_for_it(department, remotes, reviewed, backend):
    edit_project(department, pull_reviews={"app_id": REVIEWER_APP, "accounts": ["other"]})
    rt = department_of(department, a_manager([], "a"), a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await reports(rt, request_id, 1)
    assert on_main(remotes, "a.txt") == "a\n"


async def test_a_conflict_is_fixed_first(department, remotes, vd_merges, backend, tmp_path):
    vd_merges.add_check("test", None)

    async def worker(request, call):
        if "It conflicts with main" in request.prompt:
            repo = request.cwd / "repos" / "backend"
            await run(["git", "merge", "origin/main"], repo)
            (repo / "a.txt").write_text("both\n")
            return await call("finish_task", status="done", summary="merged main in")
        return await a_worker(request, call)

    rt = department_of(department, a_manager([], "a"), worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: rt.records.pulls(request_id))
        change_main(remotes, tmp_path, "a.txt", "theirs\n")
        vd_merges.checks.clear()
        await reports(rt, request_id, 1)
    assert on_main(remotes, "a.txt") == "both\n"


async def test_what_a_person_wrote_on_is_theirs_to_merge(department, remotes, vd_merges, backend):
    turns = []
    vd_merges.add_check("test", None)
    rt = department_of(department, a_manager(turns, "a"), a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(vd_merges.pulls.values()))
        vd_merges.say(pull["number"], "ana", "Wait with this one")
        vd_merges.checks.clear()
        await until(lambda: any("a person wrote on it" in turn for turn in turns))
        await asyncio.sleep(0.5)
        assert not vd_merges.merge_tries and sum("a person wrote on it" in turn for turn in turns) == 1
        vd_merges.merge(pull["number"])
        await reports(rt, request_id, 1)


async def test_a_change_that_its_manager_let_through_is_for_the_person(department, remotes, vd_merges, backend):
    turns = []

    async def manager(request, call):
        turns.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Write a.txt", repos=["backend"], name="a", files=["backend/a.txt"])
        if "worker reports blocked" in request.prompt:
            worker = (await rt.records.overview()).members[1].agent.id
            return await call("open_pull_request", repo="backend", title="Write a", summary="Good enough", agent=worker)
        return "waiting"

    rt = department_of(department, manager, a_worker, backend, answers=WRONG)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "x")
        await until(lambda: left_to_person(rt, request_id))
        await until(lambda: any("its manager let it through" in turn for turn in turns))
        await asyncio.sleep(0.5)
    assert not vd_merges.merge_tries and len(turns) == 3, "it waits for the merge, so VD does not wake it"


async def test_work_that_was_pushed_past_the_review_is_not_merged(department, remotes, vd_merges, backend, tmp_path):
    vd_merges.add_check("test", None)
    rt = department_of(department, a_manager([], "a"), a_worker, backend, answers=PASS)
    async with running(rt):
        await send_request(rt.backend, rt.names, "manager", "Write a")
        [pull] = await until(lambda: list(vd_merges.pulls.values()))
        other = tmp_path / "other"
        git(tmp_path, "clone", "-q", "-b", pull["head"]["ref"], str(remotes / "backend.git"), str(other))
        git(other, "-c", "user.name=x", "-c", "user.email=x@example.invalid", "commit", "-qm", "more", "--allow-empty")
        git(other, "push", "-q", "origin", "HEAD")
        vd_merges.checks.clear()
        await asyncio.sleep(1)
    assert not vd_merges.merge_tries


async def test_when_github_refuses_twice_the_manager_asks_the_person(department, remotes, vd_merges, backend):
    turns, vd_merges.refuses = [], "gh: GitHub is down (HTTP 502)"
    rt = department_of(department, a_manager(turns, "a"), a_worker, backend)
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: len(vd_merges.merge_tries) > 3)
        assert not await left_to_person(rt, request_id), "an outage passes"
        vd_merges.refuses, tries = REFUSED, len(vd_merges.merge_tries)
        await until(lambda: any(REFUSED in turn for turn in turns))
        assert len(vd_merges.merge_tries) <= tries + 3


async def test_a_goal_does_not_ask_the_person_to_merge_what_vd_merges(department, remotes, vd_merges):
    turn_on(department)
    vd_merges.add_check("test", None)
    rt = department_of(department, a_manager([], "a"), a_worker, await make_backend(None, "memory"))
    async with running(rt):
        request_id = await send_request(rt.backend, rt.names, "manager", "Write a")
        await until(lambda: vd_merges.pulls)
        await asyncio.sleep(0.5)
        assert waits_for(request_id, await rt.records.overview(), []).startswith("nothing: VD merges")
        assert await told(rt) == []
