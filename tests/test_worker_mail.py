"""Messages that reach a worker while it works (R45)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_backend, make_runtime
from test_flow import TIMEOUT, collect_until_final, running

from vdept.channels.terminal import send_reply, send_request
from vdept.harness.base import HarnessRequest
from vdept.harness.claude import MAIL_EVENTS, _mail_hooks


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


def manager_of(task: str, **assign):
    """A manager that assigns one task and passes on how it ended."""

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="worker", task=task, **assign)
            return "assigned"
        if "reports" in request.prompt:
            await call("finish", status="blocked", summary=request.prompt)
        return "reported"

    return manager


def address_of(request) -> str:
    return request.prompt.split("Your agent id: ")[1].split(". ")[0]


def agent_id(reply: str) -> str:
    return reply.split("agent id is ")[1].split(":")[0]


async def run_request(rt) -> str:
    async with running(rt):
        req = await send_request(rt.backend, rt.names, "manager", "x")
        seen = await asyncio.wait_for(collect_until_final(rt, req), TIMEOUT)
    return seen[-1].payload["summary"]


async def answer(rt, to: str, text: str) -> None:
    """What `vd reply` does."""
    await send_reply(rt.backend, rt.names, rt.registry.managers(), to, text)


async def until_mail(request, text: str) -> str:
    """Work in small steps until the mail is shown, as a model making tool calls would."""
    async with asyncio.timeout(TIMEOUT):
        while text not in (mail := await request.new_mail()):
            pass  # each look waits a moment for mail
    return mail


async def test_manager_corrects_a_running_worker(department, backend):
    started, addresses = asyncio.Event(), []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            reply = await call("assign_task", role="worker", task="Use table A", name="api")
            addresses.append(agent_id(reply))
            await asyncio.wait_for(started.wait(), TIMEOUT)
            assert "not working now" not in await call("send_message", to=addresses[0], text="Use table B instead")
            return "assigned and corrected"
        await call("finish", status="blocked", summary=request.prompt)
        return "reported"

    async def worker(request, call):
        started.set()
        mail = await until_mail(request, "Use table B instead")
        assert "Message from manager (agent manager-" in mail
        assert await request.new_mail() == "", "each message is shown once"
        return await call("finish_task", status="done", summary="used table B")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    assert "used table B" in await run_request(rt)
    assert addresses[0].startswith("worker-") and "api" not in addresses[0]


async def test_a_persons_answer_reaches_the_worker_that_asked(department, backend):
    async def worker(request, call):
        await call("message_human", text="Which colour?", expects_reply=True)
        address = address_of(request)
        await answer(rt, address, "Blue")
        mail = await until_mail(request, "The person wrote:\nBlue")
        return await call("finish_task", status="done", summary=mail)

    rt, _ = make_runtime(department, {"manager": manager_of("Pick a colour"), "worker": worker}, backend=backend)
    assert "Blue" in await run_request(rt)


async def test_waiting_for_a_reply_shows_what_the_manager_wrote(department):
    """send_message puts its text in another field than a report does, and it used to come out empty."""
    waiting = asyncio.Event()

    async def worker(request, call):
        manager_id = request.prompt.split("Your manager's agent id: ")[1].rstrip(".\n")
        waiting.set()
        reply = await call("send_message", to=manager_id, text="A or B?", wait_minutes=0.2)
        return await call("finish_task", status="done", summary=reply)

    async def manager(request, call):
        if "Message from worker" in request.prompt:
            await call("send_message", to=request.prompt.split("(agent ")[1].split(")")[0], text="Take B")
            return "answered"
        return await manager_of("Choose")(request, call)

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker})
    assert "Take B" in await run_request(rt)


async def test_a_retry_gets_the_mail_of_the_failed_run_again(department, backend):
    attempts = []

    async def worker(request, call):
        attempts.append(1)
        if len(attempts) == 1:
            address = address_of(request)
            await answer(rt, address, "Blue")
            await until_mail(request, "Blue")
            raise RuntimeError("the model API is down")
        await until_mail(request, "Blue")
        return await call("finish_task", status="done", summary="painted it blue")

    rt, _ = make_runtime(department, {"manager": manager_of("Paint it"), "worker": worker}, backend=backend)
    assert "painted it blue" in await run_request(rt)
    assert len(attempts) == 2


async def test_mail_for_an_idle_worker_waits_for_its_next_task_and_is_read_once(department, backend):
    shown, notes, address = [], [], []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            address.append(agent_id(await call("assign_task", role="worker", task="first")))
            return "assigned"
        if len(shown) < 3:
            for _ in range(100):  # until the worker's copy has let go of it
                if (await rt.records.get_agent(address[0])).machine is None:
                    break
                await asyncio.sleep(0.05)
            if len(shown) == 1:
                notes.append(await call("send_message", to=address[0], text="Mind the tests"))
            await call("assign_task", role="worker", task="more", agent=address[0])
            return "assigned again"
        await call("finish", status="blocked", summary="all done")
        return "reported"

    async def worker(request, call):
        shown.append(await request.new_mail())
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    await run_request(rt)
    assert "It is not working now" in notes[0]
    assert shown[0] == "" and "Mind the tests" in shown[1] and shown[2] == ""


async def test_mail_that_is_sent_twice_is_read_once(department, backend):
    shown, address = [], []

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            address.append(agent_id(await call("assign_task", role="worker", task="first")))
        elif len(shown) == 1:
            await rt.send_message(message)
            await call("assign_task", role="worker", task="second", agent=address[0])
        else:
            await call("finish", status="blocked", summary="all done")
        return "ok"

    async def worker(request, call):
        if not shown:
            await answer(rt, address_of(request), "Blue")
        shown.append(await until_mail(request, "Blue") if not shown else await request.new_mail())
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    message = None
    follow_up = rt.records.follow_up

    async def keep(sent):
        nonlocal message
        message = sent
        return await follow_up(sent)

    rt.records.follow_up = keep
    await run_request(rt)
    assert "Blue" in shown[0] and shown[1] == ""


async def test_a_mailbox_that_cannot_be_read_does_not_stop_the_work(department, monkeypatch):
    rt, _ = make_runtime(department, {"manager": manager_of("Build it")})
    pull = rt.backend.bus.pull

    async def broken(subject, durable, timeout):
        if ".job.worker-" in subject:
            raise ConnectionError("no bus")
        return await pull(subject, durable, timeout)

    async def worker(request, call):
        monkeypatch.setattr(rt.backend.bus, "pull", broken)
        assert await request.new_mail() == ""
        monkeypatch.undo()
        return await call("finish_task", status="done", summary="built")

    rt.harness.scripts["worker"] = worker
    assert "built" in await run_request(rt)


async def test_claude_is_shown_mail_after_a_tool_call_and_before_it_stops(tmp_path):
    inbox = ["Use table B"]

    async def new_mail() -> str:
        return inbox.pop() if inbox else ""

    request = HarnessRequest(
        agent=None, system_prompt="", prompt="", cwd=tmp_path, session_id="", resume=False, tools=[], max_budget_usd=1, timeout_s=1
    )
    assert _mail_hooks(request) is None
    request.new_mail = new_mail
    hooks = _mail_hooks(request)
    assert set(hooks) == set(MAIL_EVENTS)
    show = hooks["Stop"][0].hooks[0]
    shown = await show({"hook_event_name": "Stop"}, None, None)
    assert shown == {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "Use table B"}}
    assert await show({"hook_event_name": "Stop"}, None, None) == {}, "without mail the run ends"
