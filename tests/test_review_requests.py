from __future__ import annotations

import asyncio
import contextlib

import pytest
from review_helpers import (
    Model,
    ask_for_review,
    head_of,
    look,
    messages_to_jobs,
    push,
    reviewer,
)

from vdept import github
from vdept.messages.envelope import Envelope
from vdept.review.change_review.risk import Tier
from vdept.review.reviewed_repos import reviewed_repos
from vdept.review.storage import Requester, load_requester, save_requester
from vdept.runtime import reviewer as reviewer_module
from vdept.runtime.shared import JobRecord


async def test_the_manager_hears_once_when_every_try_failed(department, remotes, on_github, monkeypatch):
    monkeypatch.setattr(reviewer_module, "MINUTES_BETWEEN_TRIES", [0])
    push(remotes, "typo", {"hello.txt": "helo\n"})
    number = on_github.open("backend", "typo")["number"]
    model = Model()
    model.error = "the model API is down"
    runner, rt = reviewer(department, model)
    sent = messages_to_jobs(rt, monkeypatch)
    await save_requester(rt.backend.blobs, "acme/backend", number, Requester(job="r/main/manager", commit=await head_of(number)))
    for _ in range(7):
        await look(runner)
    assert on_github.status("vd/review")[0] == "error" and on_github.status("vd/approval") == ("", "")
    assert len(sent) == 1 and "the model API is down" in sent[0].payload["summary"]


async def test_old_findings_never_answer_a_new_request(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "helo\n"})
    number = on_github.open("backend", "typo")["number"]
    runner, rt = reviewer(department, Model())
    sent = messages_to_jobs(rt, monkeypatch)
    await look(runner)
    seen_before_the_push = await github.read_pull("acme/backend", number)
    push(remotes, "typo", {"hello.txt": "hello\n"})
    await save_requester(rt.backend.blobs, "acme/backend", number, Requester(job="r/main/manager", commit=await head_of(number)))
    ((repo, _),) = reviewed_repos(rt.project)
    await runner.look_at(repo, seen_before_the_push)
    assert sent == []
    await look(runner)
    assert ["is reviewed and approved" in env.payload["summary"] for env in sent] == [True]


async def test_news_is_sent_again_when_sending_failed(department, remotes, on_github, monkeypatch):
    push(remotes, "change", {"a.txt": "a\n"})
    number = on_github.open("backend", "change")["number"]
    runner, rt = reviewer(department, Model())
    await save_requester(rt.backend.blobs, "acme/backend", number, Requester(job="r/main/manager", commit=await head_of(number)))

    async def broken(job, env):
        raise ConnectionError

    monkeypatch.setattr(rt, "send_to_job", broken)
    with pytest.raises(ConnectionError):
        await look(runner)
    assert (await load_requester(rt.backend.blobs, "acme/backend", number)).told is None


async def test_pushes_are_reviewed_only_when_the_manager_asks(department, remotes, on_github):
    push(remotes, "typo", {"hello.txt": "helo\n"})
    number = on_github.open("backend", "typo")["number"]
    model = Model()
    runner, rt = reviewer(department, model)
    await rt.put_record(JobRecord(job="r/main/manager", role="manager", reply_to=None, branch="typo"))
    await save_requester(rt.backend.blobs, "acme/backend", number, Requester(job="r/main/manager", commit=await head_of(number)))
    await look(runner)
    asked = len(model.asked)
    push(remotes, "typo", {"hello.txt": "half a fix\n"})
    await look(runner)
    assert len(model.asked) == asked and on_github.status("vd/review")[0] == "pending"
    await save_requester(rt.backend.blobs, "acme/backend", number, Requester(job="r/main/manager", commit=await head_of(number)))
    await look(runner)
    assert len(model.asked) > asked


async def test_asking_again_after_giving_up_starts_again(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "hello\n"})
    number = on_github.open("backend", "typo")["number"]
    model = Model()
    model.error = "error_max_budget_usd"
    runner, rt = reviewer(department, model)
    sent = messages_to_jobs(rt, monkeypatch)
    for error in ("error_max_budget_usd", ""):
        model.error = error
        await ask_for_review(rt, number)
        for _ in range(3):
            await look(runner)
    assert ["could not finish" in env.payload["summary"] for env in sent] == [True, False]


async def test_giving_up_is_told_once_even_when_the_status_cannot_be_set(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "hello\n"})
    number = on_github.open("backend", "typo")["number"]
    model = Model()
    model.error = "error_max_budget_usd"
    runner, rt = reviewer(department, model)
    sent = messages_to_jobs(rt, monkeypatch)
    await ask_for_review(rt, number)
    await look(runner)
    on_github.down = {"/statuses"}
    for _ in range(4):
        with contextlib.suppress(github.GitHubError):
            await look(runner)
    assert len(sent) == 1
    on_github.down = set()
    await look(runner)
    assert on_github.status("vd/review")[0] == "error"


async def test_a_waiting_manager_hears_about_a_push_it_did_not_make(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "hello\n"})
    number = on_github.open("backend", "typo")["number"]
    runner, rt = reviewer(department, Model(Tier.MEDIUM))
    sent = messages_to_jobs(rt, monkeypatch)
    await ask_for_review(rt, number)
    await look(runner)
    push(remotes, "typo", {"hello.txt": "hello from ana\n"})
    for _ in range(3):
        await look(runner)
    assert ["has new commits" in env.payload["summary"] for env in sent] == [False, True]


async def test_a_manager_with_findings_to_fix_is_not_woken_by_its_own_pushes(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "helo\n"})
    number = on_github.open("backend", "typo")["number"]
    runner, rt = reviewer(department, Model())
    sent = messages_to_jobs(rt, monkeypatch)
    await ask_for_review(rt, number)
    await look(runner)
    push(remotes, "typo", {"hello.txt": "half a fix\n"})
    await look(runner)
    assert len(sent) == 1


async def test_a_request_during_an_answer_is_not_lost(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "hello\n"})
    number = on_github.open("backend", "typo")["number"]
    runner, rt = reviewer(department, Model())
    sent: list[Envelope] = []
    asking: list[asyncio.Task] = []

    async def publish(rt, reviewer: str, env: Envelope) -> None:
        await rt.send(rt.names.tasks(reviewer), env)

    async def send(job: str, env: Envelope) -> None:
        sent.append(env)
        if len(sent) == 1:
            push(remotes, "typo", {"hello.txt": "hello 2\n"})
            await ask_for_review(rt, number, take=publish)
            asking.append(asyncio.create_task(runner._take_one_message()))
            await asyncio.sleep(0.05)

    monkeypatch.setattr(rt, "send_to_job", send)
    await ask_for_review(rt, number)
    for _ in range(3):
        await look(runner)
    await asyncio.gather(*asking)
    await look(runner)
    assert ["is reviewed and approved" in env.payload["summary"] for env in sent] == [True, True]


async def test_a_pull_request_the_manager_asks_about_is_reviewed_whoever_opened_it(department, remotes, on_github, monkeypatch):
    push(remotes, "typo", {"hello.txt": "hello\n"})
    number = on_github.open("backend", "typo", author="stranger")["number"]
    runner, rt = reviewer(department, Model())
    sent = messages_to_jobs(rt, monkeypatch)
    await ask_for_review(rt, number)
    await look(runner)
    assert len(sent) == 1
