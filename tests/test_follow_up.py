"""The person goes on with a request, by writing in the same conversation (R47)."""

from __future__ import annotations

import asyncio
import re

import pytest
from conftest import make_backend, make_runtime, read_remote_file
from test_agent_ids import is_new
from test_flow import TIMEOUT, running, wait_closed
from typer.testing import CliRunner

from vdept.channels.terminal import NoSuchAgent, is_final, outbox, render, send_reply, send_request
from vdept.cli import app
from vdept.git import run
from vdept.messages.naming import Names
from vdept.records.base import PERSON, Message
from vdept.records.postgres import open_records

REVIEWED = "## Success criteria\n\n- [x] review: ok\n"
PLAN = "## Success criteria\n\n- [ ] run backend: test -f {file}\n"


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


async def reply(rt, to: str, text: str):
    return await send_reply(rt.backend, rt.names, rt.registry.managers(), to, text)


async def reports(rt, request_id: str, count: int) -> list:
    """The first ``count`` final reports of a request."""
    found = []
    async with asyncio.timeout(TIMEOUT):
        async for env in outbox(rt.backend.bus, rt.names, request_id, from_start=True):
            if is_final(env):
                found.append(env.payload["summary"])
                if len(found) == count:
                    return found


async def done(rt, request_id: str) -> None:
    await wait_closed(rt, (await rt.records.first_manager(request_id)).id)


async def add_file(request, call, name: str) -> str:
    """Change the code on the team branch, merge it, and finish."""
    repo = request.cwd / "repos" / "backend"
    (repo / name).write_text("x\n")
    for command in (["add", "-A"], ["commit", "-qm", name], ["push", "-q", "origin", "HEAD"]):
        result = await run(["git", *command], repo)
        assert result.ok, result.output
    await call("update_plan", markdown=PLAN.format(file=name))
    await call("merge", repo="backend")
    return await call("finish", status="done", summary=f"added {name}")


async def change_main(department, remotes, tmp_path) -> None:
    """Somebody else's work, after the request was finished."""
    other = tmp_path / "other"
    commands = (
        ["git", "clone", "-q", str(remotes / "backend.git"), str(other)],
        ["git", "-C", str(other), "config", "user.name", "x"],
        ["git", "-C", str(other), "config", "user.email", "x@example.invalid"],
        ["sh", "-c", f"cd '{other}' && echo later > later.txt && git add -A && git commit -qm later && git push -q origin HEAD"],
    )
    for command in commands:
        result = await run(command, tmp_path)
        assert result.ok, result.output


async def test_the_same_manager_goes_on_with_a_finished_request_on_another_machine(department, remotes, backend, tmp_path):
    turns = []

    async def manager(request, call):
        turns.append(request)
        if is_new(request):
            return await add_file(request, call, "payments.txt")
        assert (request.cwd / "repos" / "backend" / "later.txt").exists(), "it starts from the latest main"
        return await add_file(request, call, "refunds.txt")

    first, _ = make_runtime(department, {"manager": manager}, backend=backend, copy_id="copy-aaaaaa")
    async with running(first, ["manager"]):
        request_id = await send_request(backend, first.names, "manager", "Add payments")
        assert await reports(first, request_id, 1) == ["added payments.txt"]
        await done(first, request_id)
    await change_main(department, remotes, tmp_path)

    agent, is_reopened = await reply(first, request_id, "Also add refunds")
    assert is_reopened and await backend.records.request_status(request_id) == "working"
    second, _ = make_runtime(department, {"manager": manager}, backend=backend, copy_id="copy-bbbbbb")
    async with running(second, ["manager"]):
        assert await reports(second, request_id, 2) == ["added payments.txt", "added refunds.txt"]
        await done(second, request_id)
    assert len(turns) == 2 and turns[0].session_id == turns[1].session_id, "the same agent, with the same memory"
    assert "The person wrote:\n\nAlso add refunds" in turns[1].prompt and "it is open again" in turns[1].prompt
    for name in ("payments.txt", "later.txt", "refunds.txt"):
        assert read_remote_file(remotes / "backend.git", "main", name) is not None
    [member] = (await backend.records.overview(request_id)).members
    assert member.agent.id == agent.id and [r.machine for r in member.runs] == ["copy-aaaaaa", "copy-bbbbbb"]


async def test_a_follow_up_while_the_manager_finishes_is_not_lost(department, backend, monkeypatch):
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        await call("update_plan", markdown=REVIEWED)
        return await call("finish", status="done", summary=f"done {len(prompts)}")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    close = backend.records.close

    async def close_just_after_a_follow_up(lock):
        if len(prompts) == 1:
            _, is_reopened = await reply(rt, lock.agent_id, "Also add refunds")
            assert not is_reopened, "it has not finished yet"
        return await close(lock)

    monkeypatch.setattr(backend.records, "close", close_just_after_a_follow_up)
    async with running(rt, ["manager"]):
        request_id = await send_request(backend, rt.names, "manager", "Add payments")
        assert await reports(rt, request_id, 2) == ["done 1", "done 2"]
        await done(rt, request_id)
    assert len(prompts) == 2 and "Also add refunds" in prompts[1]


async def test_a_message_that_was_saved_but_not_sent_goes_out_later_and_is_read_once(department, backend, monkeypatch):
    prompts, rest = [], asyncio.Event()

    async def manager(request, call):
        prompts.append(request.prompt)
        if is_new(request):
            return "waiting"
        rest.set()
        return "ok"

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    monkeypatch.setattr("vdept.records.memory.RESEND_AFTER_SECONDS", 0.0)
    unsent = backend.records.unsent_messages
    monkeypatch.setattr(backend.records, "unsent_messages", lambda: unsent(0.0))
    request_id = await send_request(backend, rt.names, "manager", "x")
    agent = await backend.records.first_manager(request_id)
    message = Message(request_id, PERSON, agent.id, "Also add refunds")
    await backend.records.add_message(message)  # and then the person's terminal crashes
    async with running(rt, ["manager"]):
        await asyncio.wait_for(rest.wait(), TIMEOUT)
        async with asyncio.timeout(TIMEOUT):
            while not (await backend.records.get_message(message.id)).is_read:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        await rt.send_message(message)  # the same message once more
        async with asyncio.timeout(TIMEOUT):
            while await backend.bus.has_messages(rt.names.mailbox(agent.id)):  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    assert len(prompts) == 2 and "Also add refunds" in prompts[1]


async def finished_request(rt, text: str = "x") -> tuple[str, str]:
    """Send a request and see it through. Returns its id and its worker's."""
    request_id = await send_request(rt.backend, rt.names, "manager", text)
    await reports(rt, request_id, 1)
    await done(rt, request_id)
    [_, member] = (await rt.records.overview(request_id)).members
    return request_id, member.agent.id


async def told(rt, request_id: str, count: int) -> list[tuple[str, str]]:
    """The first things the person hears: who says it, and what."""
    found = []
    async with asyncio.timeout(TIMEOUT):
        async for env in outbox(rt.backend.bus, rt.names, request_id, from_start=True):
            found.append((env.from_, env.payload.get("text") or env.payload.get("summary")))
            if len(found) == count:
                return found


async def test_a_question_to_a_finished_worker_is_answered_without_its_manager(department, backend):
    """The person gets the answer, and the request is finished again."""
    managing, working = [], []

    async def manager(request, call):
        managing.append(request)
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it")
        await call("update_plan", markdown=REVIEWED)
        return await call("finish", status="done", summary="shipped")

    async def worker(request, call):
        working.append(request)
        return await call("finish_task", status="done", summary="built" if len(working) == 1 else "Because of the locks")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt, ["manager", "worker"]):
        request_id, worker_id = await finished_request(rt)
        turns = len(managing)
        agent, had_finished = await reply(rt, worker_id, "Why Postgres?")
        assert (agent.id, had_finished) == (worker_id, True)
        assert await told(rt, request_id, 2) == [("manager", "shipped"), ("worker", "Because of the locks")]
        assert await backend.records.request_status(request_id) == "done", "so `vd reply` can stop waiting"
    assert len(managing) == turns and working[0].session_id == working[1].session_id
    assert "The person wrote to you:\n\nWhy Postgres?" in working[1].prompt
    with pytest.raises(NoSuchAgent, match="no agent or request"):
        await reply(rt, "worker-nobody", "Blue")


async def test_a_change_by_a_finished_worker_is_merged_by_its_manager(department, remotes, backend, tmp_path):
    """The worker starts from the latest main, in the repo of its earlier task. The manager hears of it and goes on."""
    managing, working = [], []

    async def manager(request, call):
        managing.append(request.prompt)
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it", repos=["backend"])
        await call("update_plan", markdown=PLAN.format(file=f"part{len(working)}.txt"))
        await call("merge", repo="backend")
        return await call("finish", status="done", summary=f"merged {len(working)}")

    async def worker(request, call):
        working.append(request)
        repo = request.cwd / "repos" / "backend"
        assert len(working) == 1 or (repo / "later.txt").exists(), "it starts from the latest main"
        (repo / f"part{len(working)}.txt").write_text("x\n")
        return await call("finish_task", status="done", summary=f"built part {len(working)}")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt, ["manager", "worker"]):
        request_id, worker_id = await finished_request(rt)
        await change_main(department, remotes, tmp_path)
        await reply(rt, worker_id, "Make the button blue")
        assert await reports(rt, request_id, 2) == ["merged 1", "merged 2"]
        await done(rt, request_id)
        assert ("worker", "built part 2") in [(who, text.split("\n\n")[0]) for who, text in await told(rt, request_id, 3)]
    assert (
        f"Agent {worker_id} wrote:" in managing[-1] and "built part 2" in managing[-1] and "is not merged yet, in: backend" in managing[-1]
    )
    for name in ("part1.txt", "later.txt", "part2.txt"):
        assert read_remote_file(remotes / "backend.git", "main", name) is not None
    assert await backend.records.request_status(request_id) == "done"


async def test_a_question_to_a_finished_scope_does_not_wake_the_manager_above_it(department, backend):
    prompts = []

    async def manager(request, call):
        prompts.append(request.prompt)
        if is_new(request):
            return await call("delegate_scope", name="payments", task="Build it")
        await call("update_plan", markdown=REVIEWED)
        return await call("finish", status="done", summary="Because" if "Why?" in request.prompt else "shipped")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]):
        request_id, scope_id = await finished_request(rt)
        turns = len(prompts)
        await reply(rt, scope_id, "Why?")
        assert await told(rt, request_id, 2) == [("manager", "shipped"), ("manager", "Because")]
        assert await backend.records.request_status(request_id) == "done", "so `vd reply` can stop waiting"
    assert len(prompts) == turns + 1 and "You had finished this scope, and it is open again" in prompts[-1]


async def test_a_finished_worker_that_fails_tells_the_person(department, backend):
    working = []

    async def manager(request, call):
        if is_new(request):
            return await call("assign_task", role="worker", task="Build it")
        await call("update_plan", markdown=REVIEWED)
        return await call("finish", status="done", summary="shipped")

    async def worker(request, call):
        working.append(request)
        if len(working) > 1:
            raise RuntimeError("out of budget")
        return await call("finish_task", status="done", summary="built")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt, ["manager", "worker"]):
        request_id, worker_id = await finished_request(rt)
        await reply(rt, worker_id, "Make it blue")
        [_, (who, text)] = await told(rt, request_id, 2)
        assert who == "worker" and "out of budget" in text


async def test_what_agents_write_is_in_the_records(department, backend):
    """A question to the person shows how to answer it, and its envelope has the id of the saved message."""

    async def manager(request, call):
        await call("message_human", text="Which colour?", expects_reply=True)
        await call("update_plan", markdown=REVIEWED)
        return await call("finish", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]):
        request_id = await send_request(backend, rt.names, "manager", "x")
        await reports(rt, request_id, 1)
    env = await anext(outbox(backend.bus, rt.names, request_id, from_start=True))
    saved = await backend.records.get_message(env.message_id)
    assert (saved.sender, saved.recipient, saved.text, saved.is_sent) == (env.reply_to, PERSON, "Which colour?", True)
    assert render(env).endswith(f'Which colour?\n  reply with: vd reply --to {saved.sender} "..."')


def test_vd_reply_goes_to_the_latest_request_of_the_folder(department, nats_url, database, tmp_path, monkeypatch):
    where = ["-p", str(department), "--nats", nats_url, "--database", database]

    def vd(folder: str, *args: str):
        (tmp_path / folder).mkdir(exist_ok=True)
        monkeypatch.chdir(tmp_path / folder)
        return CliRunner().invoke(app, [*args, *where])

    def request_of(result) -> str:
        assert result.exit_code == 0, result.output
        return re.search(r"req-\w+", result.output).group()

    assert vd("a", "reply", "Hello").exit_code == 1
    older, latest = (request_of(vd("a", "ask", "Build it", "--no-wait")) for _ in range(2))
    elsewhere = request_of(vd("b", "ask", "Build it", "--no-wait"))
    assert request_of(vd("a", "reply", "Also add refunds")) == latest
    assert request_of(vd("b", "reply", "Also add refunds")) == elsewhere
    assert request_of(vd("a", "reply", "Also add refunds", "--to", older)) == older
    nowhere = vd("c", "reply", "Also add refunds")
    assert nowhere.exit_code == 1 and "No request was sent from this folder" in nowhere.output

    async def finish_latest() -> None:
        records = await open_records(database, Names("demo").schema)
        boss = await records.first_manager(latest)
        lock, task = await records.take(boss.id, "a"), await records.latest_task(boss.id)
        await records.mark_read(lock, [row["id"] for row in await records.pool.fetch("select id from messages")])
        await records.report(lock, task.id, "done", "ok", finished=True, agent_status="working")
        assert await records.close(lock) is None
        await records.release(lock)
        await records.aclose()

    asyncio.run(finish_latest())
    again = vd("a", "reply", "And coupons", "--no-wait")
    assert request_of(again) == latest and "had finished, and now goes on" in again.output
