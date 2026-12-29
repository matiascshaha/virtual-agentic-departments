"""A worker's work that is not pushed yet, kept in the records, so that the next try goes on with it (R35).

A workspace is gone after a crash and after each failed try. So every minute, and when a run ends, the runner copies the commits and
the changed files of each repo that are not on its remote. The copy is a git bundle, and never goes to GitHub: there it could start
checks, end up in a pull request, or carry a secret that nothing has looked for yet. It is deleted once the task is finished.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil

from ..git import Git, GitError, run
from ..records.base import LockLost
from .shared import Turn, log

REF = "refs/vd/unpushed"
MOST_BYTES = 50 * 2**20  # more is hardly code, and would make the database slow


@contextlib.asynccontextmanager
async def keeping_work(turn: Turn):
    """Keep a worker's work while it runs, and once more when the run ends."""
    if turn.task is None:
        yield
        return
    copying = asyncio.create_task(_keep_every(turn, turn.rt.keep_every))
    try:
        yield
    finally:
        copying.cancel()
        await asyncio.wait({copying})
    await keep(turn)


async def _keep_every(turn: Turn, seconds: float) -> None:
    with contextlib.suppress(LockLost):  # the heartbeat stops the work itself
        while True:
            await asyncio.sleep(seconds)
            await keep(turn)


async def keep(turn: Turn) -> None:
    """Copy what changed since the last copy. What fails is tried again the next time, and never stops the work."""
    for name, git in turn.repos.items():
        try:
            now = await _state(git, turn.me.branch)
            if now is None or now == turn.kept.get(name, (turn.start[name], await git.commit_at(f"{turn.start[name]}^{{tree}}"))):
                continue
            bundle = await _pack(git, *now)
            if len(bundle) > MOST_BYTES:
                log.warning("%s: the work in %s is too big to keep a copy of: %d MB", turn.me.id, name, len(bundle) // 2**20)
            else:
                await turn.rt.records.keep_unpushed(turn.lock, turn.task.id, name, bundle)
            turn.kept[name] = now
        except LockLost:
            raise
        except Exception as e:
            log.warning("%s: could not keep a copy of the work in %s: %s", turn.me.id, name, e)


async def put_back(turn: Turn) -> list[str]:
    """Bring the work of an earlier try into this new workspace. Returns the repos that have it."""
    found = []
    for name, bundle in (await turn.rt.records.unpushed(turn.task.id)).items():
        git = turn.repos.get(name)
        try:
            if git and await _unpack(git, turn.me.branch, bundle):
                found.append(name)
                base = await git("merge-base", turn.start[name], "HEAD", check=False)  # main can have moved on since that try
                turn.start[name] = base.output.strip() if base.ok else turn.start[name]
        except (GitError, OSError) as e:
            log.warning("%s: could not put back the work in %s: %s", turn.me.id, name, e)
    return found


async def _state(git: Git, branch: str) -> tuple[str, str] | None:
    """The last commit, and all files as they are now. None in the middle of a merge or rebase, or on another branch: the last copy is
    better then. It uses an index of its own, because the agent may be using git at the same moment."""
    is_merging = (await git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)).ok
    if is_merging or await git.current_branch() != branch:
        return None
    index = git.path / ".git" / "vd-index"
    index.with_name("vd-index.lock").unlink(missing_ok=True)  # from a copy that was stopped halfway
    shutil.copy2(index.with_name("index"), index)  # with its time: git needs it to see a change made in the same instant
    head, env = await git.commit_at("HEAD"), git.env | {"GIT_INDEX_FILE": str(index)}
    for command in (["add", "-A"], ["write-tree"]):
        done = await run(["git", *command], git.path, env)
        if not done.ok:
            raise GitError(done.tail)
    return head, done.output.strip()


async def _pack(git: Git, head: str, files: str) -> bytes:
    """What the remote does not have: the commits, and one more on top with the files as they are now."""
    path = git.path / ".git" / "vd-unpushed.bundle"
    commit = (await git("commit-tree", files, "-p", head, "-m", "Not committed yet")).output.strip()
    await git("update-ref", REF, commit)
    await git("bundle", "create", "-q", str(path), REF, "--not", "--remotes=origin")
    return path.read_bytes()


async def _unpack(git: Git, branch: str, bundle: bytes) -> bool:
    path = git.path / ".git" / "vd-unpushed.bundle"
    path.write_bytes(bundle)
    await git("fetch", "-q", str(path), REF)
    commit, head = await git.commit_at("FETCH_HEAD"), await git.commit_at("FETCH_HEAD^")
    is_all_committed = (await git("diff", "--quiet", head, commit, check=False)).ok
    if is_all_committed and await git.contains(head):
        return False  # it was pushed after all
    if await git.remote_branch_exists(branch) and not await git.contains(f"origin/{branch}", head):
        return False  # what is on the branch is newer
    await git("checkout", "-q", "-B", branch, commit)
    await git("reset", "-q", "--mixed", head)
    return True
