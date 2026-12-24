"""Which repos the project has (R52), and checking them out (R15, R51).

They are the ones in project.yaml and, with github_org, all of that organization. GitHub is asked before each task and each manager's
turn, and when a manager names a repo that VD does not know. So a new one needs no edit and no restart, and there is no copy of the
list that could be wrong.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from pathlib import Path

from .. import github
from ..backends.base import NobodyAnswers
from ..department.config import FoundRepo, Project, Repo
from ..git import Git, GitError, clone, install_commit_checks
from ..github import GitHubError, github_name, one_line, org_repos
from ..github_app import TOKEN_FILE
from ..harness.base import ToolError
from ..records.base import Agent
from .shared import Runtime, Turn, log

LOOKS_FOR_NEW = 5


async def project_repos(project: Project) -> dict[str, Repo]:
    """The project's repos as they are now, by name. One in project.yaml wins over the same one in the organization."""
    listed = {repo.name: repo for repo in project.repos}
    if not project.github_org:
        return listed
    taken = {(github_name(repo.url) or "").lower() for repo in project.repos}
    found = await org_repos(project.github_org)
    repos = listed | {repo.name: repo for repo in found if repo.name not in listed and github_name(repo.url).lower() not in taken}
    context, place = repos.get(project.context_repo), f"github.com/{project.github_org}"
    if context is None:
        raise GitError(
            f"There is no repo {project.context_repo!r} in {place} that VD can use. The agents keep their plans there. `vd github-token` makes it, if the GitHub App may create repos. Or create it, private, at "
            f"https://github.com/organizations/{project.github_org}/repositories/new, and give VD access to it: for a GitHub App that is not "
            "installed on all repos, on the App's installation page."
        )
    if isinstance(context, FoundRepo) and not context.is_private:
        raise GitError(f"The repo {context.name} in {place} is public, and it holds the agents' plans. Make it private.")
    return repos


async def refresh(rt: Runtime) -> bool:
    """Look again which repos there are. While GitHub does not answer, the last list holds, and the answer is False."""
    try:
        repos = await project_repos(rt.project)
    except GitHubError as e:
        if not rt.has_looked:
            raise GitError(
                f"could not see the repos of github.com/{rt.project.github_org}. Check github_org in project.yaml, and that VD's GitHub "
                f"login can see it: {e}"
            ) from e
        log.warning("could not see which repos github.com/%s has now; going on with the last list: %s", rt.project.github_org, e)
        return False
    rt.repos, rt.has_looked = repos, True
    rt.known_repos |= repos
    return True


async def find(rt: Runtime, name: str) -> Repo | None:
    """A repo that a manager names. It can be newer than the last look."""
    if name not in rt.repos and rt.project.github_org:
        try:
            if not await refresh(rt):
                raise ToolError(f"GitHub does not answer, so VD cannot see whether there is a repo {name!r}. Try again later")
        except GitError as e:
            raise ToolError(str(e)) from e
    return rt.repos.get(name)


async def create_repo(rt: Runtime, name: str, description: str) -> None:
    """A new private repo in the organization, which every agent can use at once (R52)."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", name) or name.endswith(".git"):
        raise ToolError(f"{name!r} is not a name for a repo: use small letters, digits and dashes, such as 'billing-api'")
    if not description.strip():
        raise ToolError("say in description what the repo is for: other agents choose by it")
    if await find(rt, name):
        raise ToolError(f"there is a repo {name!r} already")
    if problem := await _ask_for_repo(rt, name, one_line(description)):
        raise ToolError(f"the repo was not created: {problem}")
    for _ in range(LOOKS_FOR_NEW):  # GitHub's list can be a moment behind
        if await refresh(rt) and name in rt.repos:
            return
        await asyncio.sleep(rt.retry_base)
    raise ToolError(f"{name} was created, but VD cannot see it yet. Try to use it in a few minutes. Do not create another one")


async def _ask_for_repo(rt: Runtime, name: str, description: str) -> str:
    """The problem, if any."""
    if not os.environ.get(TOKEN_FILE):
        try:
            await github.create_repo(rt.project.github_org, name, description)
        except GitHubError as e:
            return str(e)
        return ""
    try:
        asked = json.dumps({"name": name, "description": description}).encode()
        return (await rt.backend.bus.ask(rt.names.new_repos, asked, timeout=60)).decode()
    except NobodyAnswers:
        await refresh(rt)
        if name in rt.repos:  # only the answer got lost
            return ""
        return "`vd github-token`, which creates them, does not answer. Tell the person, with message_human"


async def merged_commits(rt: Runtime, me: Agent) -> set[str]:
    return {pull.commit for pull in await rt.records.pulls(me.request_id) if pull.status == "merged"}


async def checkout_repos(rt: Runtime, names: list[str], dest: Path, me: Agent) -> dict[str, Git]:
    merged = await merged_commits(rt, me)
    return {name: await _check_out(rt.repo(name), dest / name, me, merged) for name in names if name in rt.known_repos}


async def _check_out(repo: Repo, dest: Path, me: Agent, merged: set[str]) -> Git:
    git = await clone(repo, dest, me.role)
    if isinstance(repo, FoundRepo) and not (await git("rev-parse", "-q", "--verify", "HEAD", check=False)).ok:
        raise GitError(
            f"The repo {repo.name} is empty, so nothing can be merged into it. A person has to add a first commit, such as a README."
        )
    await git.checkout_branch(me.branch, repo.branch, merged)
    await install_commit_checks(git)
    return git


async def open_repo(turn: Turn, name: str) -> None:
    """Check out one more repo for a manager. What it pushed there before is on its branch."""
    rt, dest = turn.rt, turn.workspace / "repos" / name
    async with turn.opening:
        if name in turn.repos:
            return
        repo = await find(rt, name)
        if repo is None or name == rt.project.context_repo:
            raise ToolError(f"{name!r} is not one of the project's code repos")
        if dest.exists():
            raise ToolError(f"repos/{name} exists already, and it is not from this tool. Move it away first")
        try:
            turn.repos[name] = await _check_out(repo, dest, turn.me, await merged_commits(rt, turn.me))
        except BaseException:  # also when the turn is stopped: half a clone would be in the way of the next try
            shutil.rmtree(dest, ignore_errors=True)
            raise
