"""The shared workspace (R14, R15, R23).

workspace/repos/ holds the repos an agent needs, cloned fresh for each task, on the agent's
own branch (R51). workspace/context/ is the context repo, which holds each
scope's plan. There is no shared volume: git, on the code host, is how work is shared.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import shutil
import sys
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from .department.config import Repo

log = logging.getLogger(__name__)

OUTPUT_TAIL = 3000
MERGE_TRIES = 10

# What tools leave behind while an agent works, and never part of a change. A repo's own .gitignore often lacks some of it.
LEFT_BY_TOOLS = (
    "__pycache__/",
    "*.pyc",
    ".pytest_cache/",
    ".ruff_cache/",
    ".mypy_cache/",
    ".coverage",
    "*.egg-info/",
    ".DS_Store",
    "node_modules/",
)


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

    async def checkout_branch(self, branch: str, main: str, merged: Collection[str] = ()) -> None:
        """Check out an agent's branch. It starts from the latest main when it is new, and again once its work is in main:
        when its last commit is one of ``merged``, or when merging it would change nothing."""
        if not await self.remote_branch_exists(branch):
            start = f"origin/{main}" if await self.remote_branch_exists(main) else "HEAD"
            await self("checkout", "-q", "-B", branch, start)
            return
        await self("checkout", "-q", "-B", branch, f"origin/{branch}")
        if await self.commit_at("HEAD") in merged or not await has_unmerged_work(self, branch, main):
            await start_again(self, main)

    async def commit_at(self, name: str) -> str:
        return (await self("rev-parse", name)).output.strip()

    async def current_branch(self) -> str:
        return (await self("rev-parse", "--abbrev-ref", "HEAD", check=False)).output.strip()

    async def contains(self, commit: str, other: str = "HEAD") -> bool:
        """Whether ``other`` was built on ``commit``."""
        return (await self("merge-base", "--is-ancestor", commit, other, check=False)).ok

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


async def commit_work(git: Git, branch: str, main: str, message: str) -> bool:
    """Commit anything left on the agent's branch. Returns whether the remote lacks something of it. A repo the agent did not
    change gets no branch, and a repo that is on another branch is left alone."""
    if await git.current_branch() != branch:
        return False
    await git.commit_all(message)
    upstream = branch if await git.remote_branch_exists(branch) else main
    ahead = await git("rev-list", "--count", f"origin/{upstream}..HEAD", check=False)
    if ahead.ok and ahead.output.strip() in ("", "0"):
        return False
    is_main = (await git("diff", "--quiet", f"origin/{main}", "HEAD", check=False)).ok
    return not is_main or await has_unmerged_work(git, branch, main)


async def start_again(git: Git, main: str) -> None:
    """Make the branch that is checked out the same as the latest main, in a way that can still be pushed."""
    if await git.contains(f"origin/{main}"):
        return
    if await git.contains("HEAD", f"origin/{main}"):
        await git("reset", "-q", "--hard", f"origin/{main}")
        return
    parents = ["-p", "HEAD", "-p", f"origin/{main}"]
    commit = (await git("commit-tree", f"origin/{main}^{{tree}}", *parents, "-m", f"Start again from {main}")).output.strip()
    await git("reset", "-q", "--hard", commit)


async def merge_main(git: Git, main: str) -> str | None:
    """Merge the latest main into the branch that is checked out. Returns the files that conflict, and then changes nothing."""
    await git("fetch", "-q", "origin", check=False)
    if not await git.remote_branch_exists(main):
        return None
    merged = await git("merge", "-q", "--no-edit", f"origin/{main}", check=False)
    if merged.ok:
        return None
    files = (await git("diff", "--name-only", "--diff-filter=U", check=False)).output.strip()
    await git("merge", "--abort", check=False)
    return files or merged.tail


async def conflicts_with_main(git: Git, main: str) -> str:
    """The files in which the committed work conflicts with the latest main; empty when it does not."""
    await git("fetch", "-q", "origin", check=False)
    merged = await git("merge-tree", "--write-tree", "--name-only", "--no-messages", f"origin/{main}", "HEAD", check=False)
    return "\n".join(merged.output.splitlines()[1:]) if merged.code == 1 else ""


async def has_unmerged_work(git: Git, branch: str, main: str) -> bool:
    """Whether merging the branch would change anything on main. A branch that was squashed into main has nothing left."""
    await git("fetch", "-q", "origin", check=False)
    if not await git.remote_branch_exists(branch):
        return False
    if not await git.remote_branch_exists(main):
        return True
    on_main = (await git("rev-parse", f"origin/{main}^{{tree}}")).output.strip()
    return await merged_tree(git, f"origin/{main}", f"origin/{branch}") != on_main


async def merged_tree(git: Git, one: str, other: str) -> str:
    """The files as they would be after a merge, without doing it. Files that conflict have git's marks in them.
    Empty when git cannot say."""
    first = (await git("merge-tree", "--write-tree", one, other, check=False)).output.split("\n", 1)[0].strip()
    return first if re.fullmatch(r"[0-9a-f]{40,64}", first) else ""


async def merge_into_main(git: Git, branch: str, main: str, message: str) -> None:
    """For a repo that is not on GitHub, so there is no pull request to merge. The branch is already pushed."""
    here = await git.current_branch()
    try:
        for _ in range(MERGE_TRIES):  # main moves in between when several agents finish together
            await git("fetch", "-q", "origin")
            if await git.remote_branch_exists(main):
                await git("checkout", "-q", "--detach", f"origin/{main}")
                merged = await git("merge", "-q", "--no-ff", "-m", message, f"origin/{branch}", check=False)
                if not merged.ok:
                    await git("merge", "--abort", check=False)
                    raise GitError(f"{branch} does not merge cleanly into {main}:\n{merged.tail}")
            else:
                await git("checkout", "-q", "--detach", f"origin/{branch}")
            pushed = await git("push", "-q", "origin", f"HEAD:refs/heads/{main}", check=False)
            if pushed.ok:
                return
            await asyncio.sleep(random.uniform(0.1, 1.0))
        raise GitError(f"could not push to {main}:\n{pushed.tail}")
    finally:
        await git("checkout", "-q", here, check=False)


async def discard_leftovers(git: Git) -> None:
    """Remove what a command left behind. Only for a repo whose own work is committed."""
    await git("reset", "-q", "--hard")
    await git("clean", "-fdq")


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
    with (dest / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("".join(f"{name}\n" for name in LEFT_BY_TOOLS))
    return git
