"""What the agents do when the usage limit of the Claude plan is reached (R64).

Claude Code then refuses every run until the limit resets, hours later at worst. Trying again a few times would fail every open
task, so the agents wait instead. One pause, in the records, holds for all of them. It is a probe and not a promise: they try
again at least every half hour, because a refused run costs nothing, and the limit can be lifted before its time.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import datetime

from ..git import GitError
from ..github import GitHubError
from ..harness.base import HarnessRequest, HarnessResult, PlanLimit
from ..records.base import PERSON, Message
from .plan import push_context
from .pull_requests import push_unfinished
from .shared import Runtime, Turn, log, run_agent
from .unpushed import keeping_work

GO_ON = (
    "The usage limit of the Claude plan stopped you, and you go on now, in the same workspace. The runner committed and pushed what "
    "was on your branch: add commits on top, and never amend, reset or rebase those. If you were waiting for an answer, wait for it "
    "again."
)


async def run_through_limits(turn: Turn, request: HarnessRequest, task_id: str | None) -> HarnessResult:
    """Run the agent. When the plan's limit stops it, keep its work safe, wait, and go on in the same session."""
    rt, next_request, spent = turn.rt, request, 0.0
    while True:
        await wait_while_paused(rt)
        started = time.monotonic()
        async with keeping_work(turn):
            result = await run_agent(turn, next_request, task_id)
        spent = None if spent is None or result.cost_usd is None else spent + result.cost_usd
        if not turn.agent.is_manager:
            await rt.records.set_place(turn.lock, "task")  # a wait for an answer may have been cut off
        # A run that timed out may have waited for an agent that was paused.
        if not (result.limit or (result.timed_out and await was_paused_since(rt, started))):
            return replace(result, cost_usd=spent)
        notes = await save_work(turn, "work so far, at the usage limit of the Claude plan")
        if result.limit:
            await pause(turn, result.limit)
        next_request = await _to_go_on(request, notes)


async def wait_while_paused(rt: Runtime) -> None:
    while True:
        left = await rt.records.pause_ends_in()
        if left is None or left <= 0:
            return
        await asyncio.sleep(left)


async def was_paused_since(rt: Runtime, started: float) -> bool:
    """Whether there was a pause at any time since then, by time.monotonic()."""
    ends_in = await rt.records.pause_ends_in()
    return ends_in is not None and ends_in > started - time.monotonic()


async def pause(turn: Turn, limit: PlanLimit) -> None:
    """Pause every agent. The person hears it once for each limit."""
    rt, when = turn.rt, "in at most 5 hours"
    if limit.resets_at is not None:
        when = datetime.fromtimestamp(limit.resets_at).astimezone().strftime("on %b %d at %H:%M %Z")
    log.warning("%s: the usage limit of the Claude plan is reached; it resets %s", turn.me.id, when)
    text = (
        f"The usage limit of the Claude plan is reached, so all agents are paused. It resets {when}. They go on by themselves then, or "
        "within half an hour of the limit being raised. No work is lost, and you do not have to do anything."
    )
    news = Message(turn.me.request_id, turn.me.id, PERSON, text)
    if saved := await rt.records.pause(turn.lock, limit.resets_at, rt.shortest_pause, rt.longest_pause, news):
        try:
            await rt.send_saved(saved)
        except Exception:  # it is in the records, so it goes out later
            log.exception("could not send the news about the pause")


async def save_work(turn: Turn, why: str) -> list[str]:
    """Push the work so far, so a machine that stops during a pause loses nothing. What fails is tried again at the next pause.
    Returns what the agent has to know about it."""
    rt, me, notes = turn.rt, turn.me, []
    for name, git in list(turn.repos.items()):  # one can be opened meanwhile
        try:
            if await git.current_branch() != me.branch:
                notes.append(f"Your work in repos/{name} is not on {me.branch}, so it was not committed or pushed.")
                continue
            if in_merge := (await git("diff", "--name-only", "--diff-filter=U")).output.strip():
                notes.append(
                    f"In repos/{name} you were in the middle of a merge. Fix git's conflict marks first in: {', '.join(in_merge.splitlines())}."
                )
            await _note_start(turn, name)
            await push_unfinished(rt, turn.lock, git, me, name, f"{me.label}: {why}")
        except (GitError, GitHubError) as e:
            log.warning("%s: could not push the work so far in %s: %s", me.id, name, e)
            notes.append(f"Your work in repos/{name} could not be pushed.")
    if turn.agent.is_manager and turn.context is not None:
        try:
            await push_context(rt, turn.context, f"{me.label}: plan so far")
        except GitError as e:
            log.warning("%s: could not push the plan before the pause: %s", me.id, e)
    return notes


async def _note_start(turn: Turn, repo: str) -> None:
    """Keep where a repo stood before a worker's task. On another machine the work is on the branch from the start, and would not
    count as this task's change."""
    git, noted = turn.repos[repo], turn.task.details.setdefault("started_from", {}) if turn.task else {}
    if turn.task is None or repo in noted:
        return
    if await git.has_changes() or await git.commit_at("HEAD") != turn.start[repo]:
        noted[repo] = turn.start[repo]
        await turn.rt.records.note(turn.lock, turn.task.id, {"started_from": noted})


async def _to_go_on(first: HarnessRequest, notes: list[str]) -> HarnessRequest:
    """The prompt goes out again only when the session does not have it: each refused run would add a copy."""
    if first.session is None or not await first.session.exists():
        return first
    prompt = " ".join([GO_ON, *notes])
    if not await first.session.has_prompt(first.prompt):
        prompt = f"{first.prompt}\n\n{prompt}"
    return replace(first, prompt=prompt, resume=True)
