from __future__ import annotations

import asyncio

from ..git import Git
from ..github import GitHubError, PullRequest, close_thread, find_pulls, merge_pull, my_login, open_pull, read_activity
from ..harness.base import ToolError, ToolSpec, schema
from ..messages.envelope import Envelope
from ..review.merge_gate import read_gate
from .criteria import check_criteria, discard_leftovers, is_already_merged, repo_of, run_criterion
from .heartbeat import heartbeat
from .plan import Criterion, parse_criteria, plan_file
from .review_requests import ask_for_news_again, forget_request
from .shared import Turn

TRIES_WHEN_MAIN_MOVES = 3
MERGE_WAIT_SECONDS = 600


def open_pull_request(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, record = turn.rt, turn.record
        name = args["repo"]
        github_repo = rt.reviewed_github_name(name)
        if github_repo is None:
            raise ToolError(f"{name!r} is not a GitHub repo that the reviewer covers; use merge")
        if record.base_branch:
            raise ToolError("your scope merges into its parent's branch, not into main; use merge")
        ok, testing = await check_criteria(turn)
        if not ok:
            raise ToolError("the work is not verified yet, so no pull request was opened:\n" + testing)
        run_criteria_of(turn, name)
        if not any(criterion.kind == "review" for criterion in parse_criteria(plan_file(turn).read_text())):
            raise ToolError(
                "add a `review:` criterion to the plan for a worker who did not write the change to read the diff, "
                "and tick it once that review is clear. The pull request's own reviewer comes after that."
            )
        base = rt.project.repo(name).branch
        commit = (await turn.repos[name]("rev-parse", f"origin/{record.branch}")).output.strip()
        try:
            pull = await _open_pull_of(github_repo, record.branch, base)
            if pull is None:
                pull = await open_pull(github_repo, record.branch, base, args["title"], description(args, testing))
        except GitHubError as e:
            raise ToolError(str(e)) from e
        if pull.is_draft:
            raise ToolError(f"{pull.url} is a draft, and drafts are not reviewed; mark it ready first")
        env = Envelope(
            type="task.assigned",
            request_id=turn.job.request_id,
            from_=turn.agent.name,
            to=rt.reviewer.name,
            reply_to=turn.address,
            scope=turn.job.scope,
            payload={"kind": "pull_request", "github_repo": github_repo, "number": pull.number, "commit": commit},
        )
        await rt.send(rt.names.tasks(rt.reviewer.name), env)
        return f"{pull.url} is open. The reviewer's result comes back as a new message, so end your turn."

    return ToolSpec(
        "open_pull_request",
        "Open a pull request for your team branch in one repo and ask the reviewer for a review. Works once the plan's "
        "criteria pass, a worker's review of the diff included. After fixing findings, push and call it again: new commits are not reviewed until you ask.",
        schema(
            {
                "repo": {"type": "string"},
                "title": {"type": "string"},
                "why": {"type": "string", "description": "the problem, what changed, and the root cause if it is a bug fix"},
                "risk": {"type": "string", "description": "what could go wrong, and for whom"},
                "how_to_revert": {"type": "string"},
            }
        ),
        handler,
    )


def run_criteria_of(turn: Turn, repo: str) -> list[Criterion]:
    criteria = [c for c in parse_criteria(plan_file(turn).read_text()) if c.kind == "run" and repo_of(turn, c) == repo]
    if not criteria:
        raise ToolError(f"the plan has no `run {repo}: <command>` criterion, so nothing checks this change")
    return criteria


def description(args: dict, testing: str) -> str:
    sections = {"Why": args["why"], "Testing": f"```\n{testing}\n```", "Risk": args["risk"], "How to revert": args["how_to_revert"]}
    return "\n\n".join(f"## {heading}\n\n{text}" for heading, text in sections.items())


def close_finding(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, name, thread_id = turn.rt, args["repo"], args["thread"]
        github_repo = rt.reviewed_github_name(name)
        if github_repo is None or not args["reason"].strip():
            raise ToolError("give a repo the reviewer covers, and the reason")
        try:
            pull = await _open_pull_of(github_repo, turn.record.branch, rt.project.repo(name).branch)
            threads = (await read_activity(pull)).threads if pull else []
            thread = next((thread for thread in threads if thread.id == thread_id), None)
            if thread is None:
                raise ToolError(f"your pull request has no thread {thread_id!r}")
            if thread.author != await my_login():
                raise ToolError(f"{thread.author} opened this thread, so only a person can close it. Fix it or ask them.")
            await close_thread(thread_id, args["reason"])
        except GitHubError as e:
            raise ToolError(str(e)) from e
        return "Closed."

    return ToolSpec(
        "close_finding",
        "Close one of the reviewer's threads without changing the code, with a short reason people can check: the finding is "
        "wrong, the behavior is intentional, or it does not matter. Never use it for a finding you could not fix.",
        schema(
            {
                "repo": {"type": "string"},
                "thread": {"type": "string", "description": "the id in brackets"},
                "reason": {"type": "string"},
            }
        ),
        handler,
    )


async def merge_reviewed(turn: Turn, name: str, git: Git) -> str:
    rt, branch, base = turn.rt, turn.record.branch, turn.rt.project.repo(name).branch
    github_repo = rt.reviewed_github_name(name)
    try:
        pull = await _open_pull_of(github_repo, branch, base)
        if pull is None:
            if await is_already_merged(turn, name, branch):
                return f"{branch} is already merged into {base}."
            raise ToolError("every change to this repo goes through a pull request; call open_pull_request first")
        await _stop_if_blocked(turn, pull)
        key = f"merge/{pull.repo}"
        if not await _wait_for_lease(turn, key):
            raise await _try_later(turn, pull, "another merge into this repo is still running")
        try:
            async with heartbeat(rt, None, key, owner=turn.address) as lost:
                await _merge_once_tested_on_latest(turn, name, git, pull, lost)
        finally:
            await rt.backend.leases.release(key, turn.address)
            await git("merge", "--abort", check=False)
            await discard_leftovers(git)
            await git("checkout", "-q", "-f", branch, check=False)
    except GitHubError as e:
        raise ToolError(str(e)) from e
    await forget_request(rt, pull)
    return f"Merged {pull.url} into {base}, after its checks passed again on the latest {base}."


async def _merge_once_tested_on_latest(turn: Turn, name: str, git: Git, pull: PullRequest, lost: asyncio.Event) -> None:
    base = pull.base_branch
    criteria = run_criteria_of(turn, name)
    for _ in range(TRIES_WHEN_MAIN_MOVES):
        await git("fetch", "-q", "origin")
        tested_on = (await git("rev-parse", f"origin/{base}")).output.strip()
        await git("checkout", "-q", "--detach", tested_on)
        merged = await git("merge", "-q", "--no-edit", pull.head, check=False)
        if not merged.ok:
            raise ToolError(f"the change does not merge cleanly into {base}; rebase it first:\n{merged.tail}")
        for criterion in criteria:
            result = await run_criterion(criterion, git)
            if not result.ok:
                raise ToolError(f"`{criterion.command}` fails once the change is merged with the latest {base}:\n{result.tail}")
        await git("fetch", "-q", "origin")
        if (await git("rev-parse", f"origin/{base}")).output.strip() == tested_on:
            await _stop_if_blocked(turn, pull)
            if lost.is_set():
                raise await _try_later(turn, pull, "another merge into this repo started meanwhile")
            await merge_pull(pull)
            return
    raise await _try_later(turn, pull, f"{base} kept moving while the checks ran")


async def _wait_for_lease(turn: Turn, key: str) -> bool:
    waited = 0.0
    while not await turn.rt.backend.leases.acquire(key, turn.address):
        if waited >= MERGE_WAIT_SECONDS:
            return False
        await asyncio.sleep(turn.rt.poll_timeout)
        waited += turn.rt.poll_timeout
    return True


async def _try_later(turn: Turn, pull: PullRequest, reason: str) -> ToolError:
    await ask_for_news_again(turn.rt, pull)
    return ToolError(f"nothing was merged: {reason}. End your turn; a message tells you when to merge.")


async def _stop_if_blocked(turn: Turn, pull: PullRequest) -> None:
    newest = await _open_pull_of(pull.repo, pull.branch, pull.base_branch)
    if newest is None or newest.head != pull.head:
        raise ToolError("nothing was merged: the pull request changed while it was being merged")
    gate = await read_gate(turn.rt.backend.blobs, newest, await my_login(), turn.rt.project.review.trusted_authors)
    if not gate.can_merge:
        raise ToolError("nothing was merged:\n" + "\n".join(f"- {reason}" for reason in gate.what_blocks))


async def _open_pull_of(github_repo: str, branch: str, base: str) -> PullRequest | None:
    return next((pull for pull in await find_pulls(github_repo, branch, base) if pull.is_open), None)
