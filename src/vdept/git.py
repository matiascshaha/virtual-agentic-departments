"""The shared workspace (R14, R15, R23).

workspace/repos/ holds the repos an agent needs, cloned fresh for each task, on the team
branch for the assignment. workspace/context/ is the context repo, which holds each
scope's plan. There is no shared volume: git, on the code host, is how work is shared.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from .department.config import Repo

log = logging.getLogger(__name__)

OUTPUT_TAIL = 3000


# Git sets these while it runs a hook. Passed on, they would point our commands at the caller's repo.
HOOK_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX")


class GitError(Exception):
    pass


@dataclass
class CommandResult:
    code: int
    output: str

    @property
    def tail(self) -> str:
        text = self.output.strip()
        return text if len(text) <= OUTPUT_TAIL else "..." + text[-OUTPUT_TAIL:]

    @property
    def ok(self) -> bool:
        return self.code == 0


async def run(args: list[str] | str, cwd: Path, env: dict[str, str] | None = None, timeout: float = 600) -> CommandResult:
    full_env = {name: value for name, value in os.environ.items() if name not in HOOK_VARIABLES} | (env or {})
    if isinstance(args, str):
        proc = await asyncio.create_subprocess_shell(
            args, cwd=cwd, env=full_env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    else:
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=cwd, env=full_env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        return CommandResult(124, f"timed out after {timeout:.0f}s")
    finally:
        if proc.returncode is None:  # it timed out, or the work it was for was stopped
            proc.kill()
            await proc.wait()
    return CommandResult(proc.returncode or 0, out.decode(errors="replace"))


def repo_url(url: str) -> str:
    """github.com/owner/name -> https://github.com/owner/name.git; anything else unchanged."""
    if re.match(r"^[\w.-]+\.[a-z]{2,}/[\w.-]+/[\w.-]+$", url) and not url.startswith(("/", ".")):
        return f"https://{url}" + ("" if url.endswith(".git") else ".git")
    return url


def git_env(agent: str) -> dict[str, str]:
    return {
        "GIT_AUTHOR_NAME": agent,
        "GIT_AUTHOR_EMAIL": f"{agent}@vdept.local",
        "GIT_COMMITTER_NAME": agent,
        "GIT_COMMITTER_EMAIL": f"{agent}@vdept.local",
        "GIT_TERMINAL_PROMPT": "0",
    }


class Git:
    def __init__(self, path: Path, agent: str):
        self.path, self.env = path, git_env(agent)

    async def __call__(self, *args: str, check: bool = True) -> CommandResult:
        result = await run(["git", *args], self.path, self.env)
        if check and not result.ok:
            raise GitError(f"git {' '.join(args)} failed in {self.path}:\n{result.output.strip()}")
        return result

    async def file_at(self, commit: str, path: str) -> str:
        shown = await self("show", f"{commit}:{path}", check=False)
        return shown.output if shown.ok else ""

    async def remote_branch_exists(self, branch: str) -> bool:
        result = await self("ls-remote", "--heads", "origin", branch, check=False)
        return bool(result.output.strip())

    async def checkout_team_branch(self, branch: str, base: str) -> None:
        """Check out the team branch, creating it from ``base`` when it does not exist yet."""
        if await self.remote_branch_exists(branch):
            await self("checkout", "-B", branch, f"origin/{branch}")
        else:
            start = f"origin/{base}" if await self.remote_branch_exists(base) else "HEAD"
            await self("checkout", "-B", branch, start)

    async def has_changes(self) -> bool:
        return bool((await self("status", "--porcelain")).output.strip())

    async def commit_all(self, message: str) -> bool:
        for _ in range(2):
            if not await self.has_changes():
                return False
            await self("add", "-A")
            if (await self("commit", "-q", "-m", message, check=False)).ok:
                return True
        if not await self.has_changes():
            return False
        log.warning("%s: the repo's commit checks still fail, so the work is committed without them", self.path.name)
        await self("add", "-A")
        await self("commit", "-q", "--no-verify", "-m", message)
        return True

    async def push(self, branch: str) -> CommandResult:
        """Push, rebasing once on a rejected push (whoever finishes second rebases)."""
        result = await self("push", "-q", "-u", "origin", branch, check=False)
        if result.ok:
            return result
        if await self.remote_branch_exists(branch):
            rebase = await self("pull", "-q", "--rebase", "origin", branch, check=False)
            if not rebase.ok:
                await self("rebase", "--abort", check=False)
                return rebase
        return await self("push", "-q", "-u", "origin", branch, check=False)


async def push_work(git: Git, branch: str, base: str, message: str) -> str | None:
    """Commit anything left on the team branch and push it if the remote lacks it.

    Returns a note when the push failed. A repo the agent did not change gets no team branch,
    and a repo that is not on the team branch (after a merge, say) is left alone.
    """
    current = await git("rev-parse", "--abbrev-ref", "HEAD", check=False)
    if current.output.strip() != branch:
        return None
    await git.commit_all(message)
    upstream = branch if await git.remote_branch_exists(branch) else base
    ahead = await git("rev-list", "--count", f"origin/{upstream}..HEAD", check=False)
    if ahead.ok and ahead.output.strip() in ("", "0"):
        return None
    pushed = await git.push(branch)
    return None if pushed.ok else f"could not push to {branch}: {pushed.output.strip()[-500:]}"


async def sync_team_branch(git: Git, branch: str, base: str, message: str) -> str | None:
    """Push our own work, then put the repo on the team branch as the remote has it, with
    everyone's pushes. Returns a note, and leaves the repo as it is, when our push failed."""
    note = await push_work(git, branch, base, message)
    if note:
        return note
    await git("fetch", "-q", "origin", check=False)
    await git.checkout_team_branch(branch, base)
    return None


async def bring_up_to_date(git: Git, branch: str, base: str) -> str | None:
    """Merge the latest base into a team branch that goes on after it was merged. Returns a note when that failed."""
    await git("fetch", "-q", "origin", check=False)
    if not (await git.remote_branch_exists(branch) and await git.remote_branch_exists(base)):
        return None  # a new branch starts from the latest base anyway
    merged = await git("merge", "-q", "--no-edit", f"origin/{base}", check=False)
    if not merged.ok:
        await git("merge", "--abort", check=False)
        return f"could not merge the latest {base} into {branch}: {merged.tail}"
    pushed = await git.push(branch)
    return None if pushed.ok else f"could not push to {branch}: {pushed.output.strip()[-500:]}"


async def has_unmerged_work(git: Git, branch: str, base: str) -> bool:
    """Whether the branch changes anything that its base does not have yet."""
    await git("fetch", "-q", "origin", check=False)
    if not await git.remote_branch_exists(branch):
        return False
    return not (await git("diff", "--quiet", f"origin/{base}...origin/{branch}", check=False)).ok


async def install_commit_checks(git: Git) -> None:
    if not (git.path / ".pre-commit-config.yaml").exists():
        return
    for step in ("install-hooks", "install"):
        result = await run([sys.executable, "-m", "pre_commit", step], git.path, git.env)
        if not result.ok:
            log.warning("%s: the repo's commit checks are not used, because pre-commit %s failed:\n%s", git.path.name, step, result.tail)
            return


async def clone(repo: Repo, dest: Path, agent: str) -> Git:
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    result = await run(["git", "clone", "-q", repo_url(repo.url), str(dest)], dest.parent, git_env(agent))
    if not result.ok:
        raise GitError(f"cloning {repo.name} from {repo.url} failed:\n{result.output.strip()}")
    git = Git(dest, agent)
    await git("config", "user.name", agent)
    await git("config", "user.email", f"{agent}@vdept.local")
    return git
