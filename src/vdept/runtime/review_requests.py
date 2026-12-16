from __future__ import annotations

from ..github import PullRequest, read_pull
from ..messages.envelope import Envelope
from ..messages.naming import JobKey
from ..review.merge_gate import Gate
from ..review.storage import (
    FailedTries,
    Requester,
    Told,
    load_requested_pulls,
    load_requester,
    save_failed_tries,
    save_requested_pulls,
    save_requester,
)
from .shared import Runtime


async def take_request(rt: Runtime, reviewer: str, env: Envelope) -> None:
    if env.payload.get("kind") != "pull_request":
        if env.reply_to:
            await _send(rt, reviewer, env.reply_to, "blocked", "I only review pull requests, and I find those on GitHub myself.")
        return
    repo, number, blobs = env.payload["github_repo"], env.payload["number"], rt.backend.blobs
    await save_requester(blobs, repo, number, Requester(job=env.reply_to or "", commit=env.payload["commit"]))
    await save_failed_tries(blobs, repo, number, FailedTries())
    await save_requested_pulls(blobs, repo, await load_requested_pulls(blobs, repo) | {number})


async def forget_request(rt: Runtime, pull: PullRequest) -> None:
    await save_requester(rt.backend.blobs, pull.repo, pull.number, Requester(job=""))


async def ask_for_news_again(rt: Runtime, pull: PullRequest) -> None:
    if requester := await load_requester(rt.backend.blobs, pull.repo, pull.number):
        await save_requester(rt.backend.blobs, pull.repo, pull.number, requester.model_copy(update={"told": None}))


async def is_waiting_for_manager(rt: Runtime, pull: PullRequest) -> bool:
    requester = await load_requester(rt.backend.blobs, pull.repo, pull.number)
    if requester is None or requester.commit == pull.head:
        return False
    record = await rt.get_record(requester.job)
    return record is not None and record.status == "open"


async def tell_about_push(rt: Runtime, reviewer: str, pull: PullRequest) -> None:
    blobs = rt.backend.blobs
    requester = await load_requester(blobs, pull.repo, pull.number)
    if requester is None or pull.head in (requester.commit, requester.told_about_push):
        return
    told = requester.told
    has_work_left = told and (told.threads or told.failing or told.objections)
    if has_work_left or (await read_pull(pull.repo, pull.number)).head != pull.head:
        return
    text = f"{pull.url} has new commits since you asked for a review. When they are ready, call open_pull_request again."
    await _send(rt, reviewer, requester.job, "done", text)
    await save_requester(blobs, pull.repo, pull.number, requester.model_copy(update={"told_about_push": pull.head}))


async def tell_requester(rt: Runtime, reviewer: str, repo: str, number: int, status: str, text: str) -> None:
    if requester := await load_requester(rt.backend.blobs, repo, number):
        await _send(rt, reviewer, requester.job, status, text)


async def tell_if_news(rt: Runtime, reviewer: str, pull: PullRequest, gate: Gate) -> None:
    blobs = rt.backend.blobs
    requester = await load_requester(blobs, pull.repo, pull.number)
    if requester is None or requester.commit != pull.head:
        return
    now = Told(
        commit=pull.head,
        ready=gate.can_merge,
        failing=gate.failing,
        threads=[thread.id for thread in gate.open_threads],
        objections=[objection.person for objection in gate.objections],
    )
    if is_news(requester.told, now):
        await _send(rt, reviewer, requester.job, "done", gate_message(pull, gate))
    if requester.told != now:
        await save_requester(blobs, pull.repo, pull.number, requester.model_copy(update={"told": now}))


def is_news(before: Told | None, now: Told) -> bool:
    return (
        before is None
        or before.commit != now.commit
        or (now.ready and not before.ready)
        or not set(now.failing) <= set(before.failing)
        or not set(now.threads) <= set(before.threads)
        or not set(now.objections) <= set(before.objections)
    )


async def tell_about_closed_pulls(rt: Runtime, reviewer: str, repo: str, still_open: set[int]) -> None:
    blobs = rt.backend.blobs
    for number in sorted(await load_requested_pulls(blobs, repo) - still_open):
        pull = await read_pull(repo, number)
        if pull.is_open:
            continue
        result = "merged" if pull.is_merged else "closed without merging"
        await tell_requester(rt, reviewer, repo, number, "done", f"{pull.url} was {result}.")
        await save_requested_pulls(blobs, repo, await load_requested_pulls(blobs, repo) - {number})


def gate_message(pull: PullRequest, gate: Gate) -> str:
    if gate.can_merge:
        return f"{pull.url} is reviewed and approved, and its checks pass. Merge it with the merge tool."
    lines = [f"{pull.url} cannot merge yet:", *(f"- {reason}" for reason in gate.what_blocks)]
    if gate.open_threads:
        lines.append("\nOpen threads. Fix each one everywhere it applies, or close the reviewer's with close_finding and a reason:")
        lines += [f"\n[{thread.id}] {thread.conversation}" for thread in gate.open_threads]
    return "\n".join(lines)


async def _send(rt: Runtime, reviewer: str, job: str, status: str, summary: str) -> None:
    target = JobKey.parse(job)
    env = Envelope(
        type=f"task.{status}",
        request_id=target.request_id,
        from_=reviewer,
        to=target.role,
        scope=target.scope,
        payload={"summary": summary, "job": reviewer},
    )
    await rt.send_to_job(job, env)
