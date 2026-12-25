"""How a change goes from an agent's branch to main (R51).

The runner does this, not the agent: once a change has passed its checks and the code review (gate.py), its branch is
pushed and its pull request opened. Nothing here merges on GitHub (merging.py does, until the PR bot is there). What did not pass is pushed too, so no work is lost,
but a pull request that it changes becomes a draft first, so nobody merges it by mistake. A repo that is not on GitHub
has no pull requests, so there the change goes straight to main.
"""

from __future__ import annotations

from dataclasses import replace

from .. import github
from ..git import Git, GitError, commit_work, has_unmerged_work, merge_into_main
from ..records.base import Agent, Lock, Pull
from .shared import Runtime


async def open_pulls(rt: Runtime, request_id: str, *agent_ids: str) -> list[Pull]:
    return [p for p in await rt.records.pulls(request_id) if p.status == "open" and not p.is_gone and p.agent_id in agent_ids]


async def _find(rt: Runtime, me: Agent, repo: str) -> tuple[github.PullRequest | None, Pull | None]:
    """The branch's open pull request, as GitHub has it and as the records do."""
    on_github, main = github.github_name(rt.repo(repo).url), rt.repo(repo).branch
    if on_github is None:
        return None, None
    found = next((pull for pull in await github.find_pulls(on_github, me.branch, main) if pull.is_open), None)
    return found, found and next((pull for pull in await rt.records.pulls(me.request_id) if pull.url == found.url), None)


async def _push(git: Git, branch: str) -> None:
    pushed = await git.push(branch)
    if not pushed.ok:
        raise GitError(f"could not push to {branch}: {pushed.output.strip()[-500:]}")


async def hand_in(
    rt: Runtime, lock: Lock, git: Git, me: Agent, repo: str, title: str, description: str, has_passed: bool = True
) -> tuple[str, bool]:
    """Open or update the pull request of a change that passed, or that a manager let through. Returns what to report, and whether it is on main already."""
    on_github, main = github.github_name(rt.repo(repo).url), rt.repo(repo).branch
    if await commit_work(git, me.branch, main, f"{me.label}: {title}"):
        await _push(git, me.branch)
    found, known = await _find(rt, me, repo)
    if not await has_unmerged_work(git, me.branch, main):
        return f"repos/{repo}: nothing to merge, {main} has all of it", False
    if on_github is None:
        await merge_into_main(git, me.branch, main, f"{title} ({me.id})")
        return f"repos/{repo}: merged into {main} (it is not on GitHub, so it has no pull request)", True
    commit = await git.commit_at(f"origin/{me.branch}")
    pull = found or await github.open_pull(on_github, me.branch, main, title, f"{description}\n\nRequest {me.request_id}, by {me.label}.")
    if known and known.is_held and pull.is_draft:
        await github.set_draft(on_github, pull.number, False)
    await rt.records.save_pull(Pull(pull.url, me.id, repo, pull.number, me.branch, commit, has_passed=has_passed), lock)
    return f"repos/{repo}: pull request {pull.url} {'has the new work' if found else 'is open'}. It is not merged yet", False


async def push_unfinished(rt: Runtime, lock: Lock, git: Git, me: Agent, repo: str, message: str) -> None:
    """Keep work that did not pass, or that nobody handed in."""
    on_github, main = github.github_name(rt.repo(repo).url), rt.repo(repo).branch
    if not await commit_work(git, me.branch, main, message):
        return
    try:
        found, known = await _find(rt, me, repo)
    except github.GitHubError:
        if any(pull.repo == repo for pull in await open_pulls(rt, me.request_id, me.id)):
            raise  # somebody could merge what is pushed now
        found = known = None  # VD opened none, and the work must not be lost
    if found and not found.is_draft:
        pull = known or Pull(found.url, me.id, repo, found.number, me.branch, found.head)
        await rt.records.save_pull(replace(pull, agent_id=me.id, status="open", is_held=True), lock)
        await github.set_draft(on_github, found.number, True)
    await _push(git, me.branch)
