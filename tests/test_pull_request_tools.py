from __future__ import annotations

import asyncio
import contextlib

import pytest
from conftest import git, make_runtime, read_remote_file
from fake_github import BOT
from review_helpers import (
    PLAN,
    Model,
    push,
    wait_for_file,
)
from test_flow import TIMEOUT, collect_until_final, running

from vdept import github
from vdept.backends.nats import nats_backend
from vdept.channels.terminal import is_final, send_request
from vdept.messages.naming import Names
from vdept.review.change_review.risk import Tier


@pytest.mark.parametrize("over", ["memory", "nats"])
async def test_the_manager_merges_only_through_the_reviewer(department, remotes, on_github, over, request):
    log: list[str] = []
    pull = dict(repo="backend", title="Say hello", why="Needed", risk="None", how_to_revert="Revert the merge")

    async def manager(request, call):
        hello = request.cwd / "repos" / "backend" / "hello.txt"
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=PLAN)
            log.append(await call("open_pull_request", **pull))
            hello.write_text("helo\n")
            log.append(await call("merge", repo="backend"))
            log.append(await call("open_pull_request", **pull))
        elif "Open threads" in request.prompt:
            assert "It says helo." in request.prompt
            log.append(await call("merge", repo="backend"))
            hello.write_text("hello\n")
            log.append(await call("open_pull_request", **pull))
        elif "Merge it with the merge tool" in request.prompt:
            log.append(await call("merge", repo="backend"))
            log.append(await call("finish", status="done", summary="merged"))
        else:
            log.append("waiting: " + request.prompt)
            on_github.add_opinion(1, BOT, "APPROVED")
            log.append(await call("merge", repo="backend"))
            on_github.add_opinion(1, "ana", "APPROVED")
        return "ok"

    backend = None
    if over == "nats":
        backend = await nats_backend(request.getfixturevalue("nats_url"), Names("demo"))
    rt, harness = make_runtime(department, {"manager": manager}, backend=backend, review_every=0.1)
    harness.answers = Model(Tier.MEDIUM)
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        seen = []
        with contextlib.suppress(TimeoutError):
            seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    if backend:
        await backend.close()
    text = "\n=====\n".join(log)
    assert seen and is_final(seen[-1]), text
    assert "not verified yet" in log[0]
    assert "call open_pull_request first" in log[1]
    assert "1 open review thread(s)" in log[3]
    assert "Approval: 0 of 1 people" in log[5], text
    assert "Approval: 0 of 1 people" in log[6], "the department's own approval never counts"
    assert log[7].startswith("Merged https://github.com/acme/backend/pull/"), text
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
    body = on_github.pulls[1]["body"]
    assert all(f"## {heading}" in body for heading in ("Testing", "Risk", "How to revert"))


async def test_the_merge_runs_the_checks_again_with_the_latest_main(department, remotes, on_github):
    """Two changes that pass alone can break main together."""
    log: list[str] = []
    plan = PLAN.replace("test -f hello.txt", "test ! -f hello.txt -o ! -f other.txt")

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=plan)
            (request.cwd / "repos" / "backend" / "hello.txt").write_text("hello\n")
            await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h")
            push(remotes, "main", {"other.txt": "other\n"})
            return "ok"
        log.append(await call("merge", repo="backend"))
        await call("finish", status="blocked", summary="broken together")
        return "ok"

    rt, harness = make_runtime(department, {"manager": manager}, review_every=0.1)
    harness.answers = Model()
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert "fails once the change is merged with the latest main" in log[0]
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") is None


async def test_a_person_can_stop_a_merge_while_the_checks_run(department, remotes, on_github):
    log: list[str] = []
    stop = remotes.parent / "stop"

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call(
                "update_plan",
                markdown=PLAN.replace("test -f hello.txt", f"test -f hello.txt && (git symbolic-ref -q HEAD || (touch {stop}; sleep 1))"),
            )
            (request.cwd / "repos" / "backend" / "hello.txt").write_text("hello\n")
            await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h")
            return "ok"
        merging = asyncio.create_task(call("merge", repo="backend"))
        await wait_for_file(stop)
        on_github.add_opinion(1, "ana", "CHANGES_REQUESTED", "STOP")
        log.append(await merging)
        await call("finish", status="blocked", summary="stopped")
        return "ok"

    rt, harness = make_runtime(department, {"manager": manager}, review_every=0.1)
    harness.answers = Model()
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert "ana asked for changes: STOP" in log[0]
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") is None


async def test_the_manager_closes_the_reviewers_threads_but_not_a_persons(department, remotes, on_github):
    log: list[str] = []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=PLAN)
            (request.cwd / "repos" / "backend" / "hello.txt").write_text("helo\n")
            await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h")
            return "ok"
        theirs = on_github.add_thread(1, "ana", "Why?")
        for thread in (on_github.threads[1][0], theirs):
            log.append(await call("close_finding", repo="backend", thread=thread["id"], reason="It is intentional."))
        await call("finish", status="blocked", summary="stopped")
        return "ok"

    rt, harness = make_runtime(department, {"manager": manager}, review_every=0.1)
    harness.answers = Model()
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert log[0] == "Closed." and "only a person can close it" in log[1]
    assert [thread["isResolved"] for thread in on_github.threads[1]] == [True, False]


@pytest.mark.parametrize(
    ("missing", "answer"),
    [
        ("- [x] review: the diff, by a worker\n", "add a `review:` criterion"),
        ("- [ ] run backend: test -f hello.txt\n", "nothing checks this"),
    ],
)
async def test_no_pull_request_without_a_check_and_a_second_reader(department, remotes, on_github, missing, answer):
    log: list[str] = []

    async def manager(request, call):
        await call("update_plan", markdown=PLAN.replace(missing, ""))
        (request.cwd / "repos" / "backend" / "hello.txt").write_text("hello\n")
        log.append(await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h"))
        await call("finish", status="blocked", summary="stopped")
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert answer in log[0] and not on_github.pulls


async def test_two_merges_wait_for_each_other(department, remotes, on_github):
    log: list[str] = []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=PLAN)
            (request.cwd / "repos" / "backend" / "hello.txt").write_text("hello\n")
            await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h")
            return "ok"
        merging = asyncio.create_task(call("merge", repo="backend"))
        await asyncio.sleep(0.3)
        assert not merging.done()
        await rt.backend.leases.release("merge/acme/backend", "other/main/manager")
        log.append(await merging)
        await call("finish", status="done", summary="merged")
        return "ok"

    rt, harness = make_runtime(department, {"manager": manager}, review_every=0.1, renew_every=10)
    harness.answers = Model()
    await rt.backend.leases.acquire("merge/acme/backend", "other/main/manager")
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert log[0].startswith("Merged")


@pytest.mark.parametrize("branch_is_deleted", [True, False])
async def test_the_manager_can_finish_after_a_person_merged(department, remotes, on_github, branch_is_deleted):
    log: list[str] = []

    async def manager(request, call):
        repo = request.cwd / "repos" / "backend"
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=PLAN)
            (repo / "hello.txt").write_text("hello\n")
            await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h")
        elif "0 of 1 people" in request.prompt:
            pull = on_github.fresh(on_github.pulls[1])
            on_github.merge("backend", pull, pull["head"]["sha"])
            if branch_is_deleted:
                git(remotes / "backend.git", "update-ref", "-d", f"refs/heads/{pull['head']['ref']}")
                git(repo, "checkout", "-q", "--detach", "origin/main")
        elif "was merged" in request.prompt:
            log.append(await call("merge", repo="backend"))
            log.append(await call("finish", status="done", summary="merged"))
        return "ok"

    rt, harness = make_runtime(department, {"manager": manager}, review_every=0.1)
    harness.answers = Model(Tier.MEDIUM)
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert "already merged" in log[0] and "ERROR" not in log[1]


async def test_files_the_checks_leave_behind_are_not_pushed(department, remotes, on_github):
    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("update_plan", markdown=PLAN.replace("test -f hello.txt", "test -f hello.txt && date > report.txt"))
            (request.cwd / "repos" / "backend" / "hello.txt").write_text("hello\n")
            await call("open_pull_request", repo="backend", title="t", why="w", risk="r", how_to_revert="h")
            return "ok"
        await call("merge", repo="backend")
        await call("finish", status="done", summary="merged")
        return "ok"

    rt, harness = make_runtime(department, {"manager": manager}, review_every=0.1)
    harness.answers = Model()
    async with running(rt):
        req = await send_request(rt.backend.bus, rt.names, "manager", "Say hello")
        await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    assert read_remote_file(remotes / "backend.git", "main", "hello.txt") == "hello\n"
    for branch in ("main", on_github.pulls[1]["head"]["ref"]):
        assert read_remote_file(remotes / "backend.git", branch, "report.txt") is None


async def test_merging_uses_a_method_the_repo_allows(department, remotes, on_github):
    push(remotes, "change", {"a.txt": "a\n"})
    on_github.settings = {"allow_merge_commit": False, "allow_squash_merge": True}
    await github.merge_pull(await github.read_pull("acme/backend", on_github.open("backend", "change")["number"]))
    assert on_github.merge_methods == ["squash"]
