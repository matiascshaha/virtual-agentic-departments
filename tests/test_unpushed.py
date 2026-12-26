"""A worker that is cut off gets its work back, also what it had not pushed or committed (R35)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_backend, make_bare_repo, make_runtime, read_remote_file
from test_flow import TIMEOUT
from test_many_agents import all_running, until
from test_pull_requests import change_main
from test_worker_mail import manager_of, run_request

from vdept.channels.terminal import send_request
from vdept.department.config import Repo
from vdept.git import Git, clone, run
from vdept.runtime.unpushed import _pack, _state, _unpack


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param, lock_seconds=2.0, ack_wait=2.0)
    yield b
    await b.close()


async def git(repo, *args) -> str:
    result = await run(["git", "-c", "user.name=x", "-c", "user.email=x@example.invalid", *args], repo)
    assert result.ok, result.output
    return result.output.strip()


async def half_the_work(repo) -> None:
    (repo / ".gitignore").write_text(".env\n")
    (repo / "committed.txt").write_text("one\n")
    await git(repo, "add", "-A")
    await git(repo, "commit", "-qm", "half")
    (repo / "committed.txt").write_text("two\n")
    (repo / "new.txt").write_text("new\n")
    (repo / "README.md").unlink()
    (repo / ".env").write_text("KEY=secret\n")


async def check_it_is_back(repo) -> None:
    assert (await git(repo, "log", "-1", "--format=%s")) == "half"
    assert sorted((await git(repo, "status", "--porcelain")).split()) == ["??", "D", "M", "README.md", "committed.txt", "new.txt"]
    assert ((repo / "committed.txt").read_text(), (repo / "new.txt").read_text()) == ("two\n", "new\n")
    assert not (repo / ".env").exists()


async def refs(remotes) -> str:
    return await git(remotes / "backend.git", "for-each-ref", "--format=%(refname)")


async def test_the_next_try_goes_on_with_the_work_of_a_failed_one(department, backend, remotes):
    prompts, task_ids = [], []

    async def worker(request, call):
        prompts.append(request.prompt)
        repo = request.cwd / "repos" / "backend"
        if len(prompts) == 1:
            await half_the_work(repo)
            raise RuntimeError("Claude cannot be reached")
        [task_id] = [m.task.id for m in (await backend.records.overview()).members if m.agent.role == "worker"]
        task_ids.append(task_id)
        assert list(await backend.records.unpushed(task_id)) == ["backend"]
        assert await refs(remotes) == "refs/heads/main", "nothing went to the remote"
        await check_it_is_back(repo)
        return await call("finish_task", status="done", summary="nothing was left to do")

    rt, _ = make_runtime(department, {"manager": manager_of("Build it", repos=["backend"]), "worker": worker}, backend)
    summary = await run_request(rt)
    assert "worker reports done" in summary and "The code review passed" in summary, "the work counts as this task's change"
    assert "Your work in repos/backend was put back" in prompts[1] and "put back" not in prompts[0]
    assert read_remote_file(remotes / "backend.git", "main", "committed.txt") == "two\n"
    assert await backend.records.unpushed(task_ids[0]) == {}
    assert "refs/vd" not in await refs(remotes)


async def test_another_machine_goes_on_with_the_work_of_one_that_died(department, backend, remotes, tmp_path):
    prompts, is_half = [], asyncio.Event()

    async def worker(request, call):
        prompts.append(request.prompt)
        repo = request.cwd / "repos" / "backend"
        if len(prompts) == 1:
            await half_the_work(repo)
            is_half.set()
            await asyncio.sleep(TIMEOUT)
        await check_it_is_back(repo)
        return await call("finish_task", status="done", summary="ok")

    async def the_task():
        return next((m.task for m in (await backend.records.overview()).members if m.agent.role == "worker"), None)

    async def finished_task():
        task = await the_task()
        return task if task.is_finished else None

    scripts = {"manager": manager_of("Build it", repos=["backend"]), "worker": worker}
    first, _ = make_runtime(department, scripts, backend, keep_every=0.1)
    async with all_running(first):
        await send_request(backend, first.names, "manager", "x")
        await asyncio.wait_for(is_half.wait(), TIMEOUT)
        await until(lambda: _copy_of(backend, the_task))
        await asyncio.sleep(0.5)  # a copy can have been made halfway
    change_main(remotes, tmp_path, "other.txt", "main moved on\n")
    second, _ = make_runtime(department, scripts, backend)
    async with all_running(second):
        task = await until(finished_task)
    assert task.status == "done" and "The code review passed" in task.result
    assert read_remote_file(remotes / "backend.git", "main", "new.txt") == "new\n"
    assert read_remote_file(remotes / "backend.git", "main", "other.txt") == "main moved on\n"


async def _copy_of(backend, the_task):
    return await backend.records.unpushed((await the_task()).id)


async def test_a_copy_leaves_the_agents_git_alone_and_never_replaces_newer_work(tmp_path):
    remote = make_bare_repo(tmp_path, "api", {"README.md": "one\n"})

    async def workspace(name: str) -> Git:
        repo = await clone(Repo(name="api", url=str(remote)), tmp_path / name, "worker")
        await repo.checkout_branch("req-1/api", "main")
        return repo

    first = await workspace("first")
    (first.path / "a.txt").write_text("a\n")
    await first("add", "a.txt")
    (first.path / "b.txt").write_text("b\n")
    before = await git(first.path, "status", "--porcelain")
    bundle = await _pack(first, *await _state(first, "req-1/api"))
    assert await git(first.path, "status", "--porcelain") == before and before.split() == ["A", "a.txt", "??", "b.txt"]
    assert await _state(first, "another-branch") is None

    second = await workspace("second")
    (second.path / "c.txt").write_text("c\n")
    await second.commit_all("newer")
    assert (await second.push("req-1/api")).ok
    third = await workspace("third")
    assert not await _unpack(third, "req-1/api", bundle)
    assert (third.path / "c.txt").exists() and not (third.path / "a.txt").exists()

    await second("checkout", "-q", "-b", "side", "main")
    (second.path / "c.txt").write_text("not c\n")
    await second.commit_all("side")
    await second("checkout", "-q", "req-1/api")
    assert not (await second("merge", "-q", "side", check=False)).ok
    assert await _state(second, "req-1/api") is None, "in the middle of a merge"
