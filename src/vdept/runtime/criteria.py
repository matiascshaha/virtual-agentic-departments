from __future__ import annotations

from ..git import CommandResult, Git, run, sync_team_branch
from ..github import find_pulls
from .plan import Criterion, parse_criteria, plan_file
from .shared import Turn

TIMEOUT_SECONDS = 1800


async def prepare_repo(git: Git, branch: str, base: str, agent: str) -> str | None:
    """Push the agent's own work on the branch, then check out the branch as everyone pushed it."""
    note = await sync_team_branch(git, branch, base, f"{agent}: work before checking the criteria")
    if note:
        return note
    if not await git.remote_branch_exists(branch):
        return f"team branch {branch} does not exist on the remote yet: nobody has pushed work to it"
    return None


async def check_criteria(turn: Turn) -> tuple[bool, str]:
    path = plan_file(turn)
    if not path.exists():
        return False, "No plan file yet."
    criteria = [c for c in parse_criteria(path.read_text()) if c.kind in ("run", "review")]
    if not criteria:
        return False, "The plan has no run or review criteria. Add them to its '## Success criteria' checklist."
    record = turn.record
    lines, all_ok = [], True
    prepared: dict[str, str | None] = {}
    for c in criteria:
        ok, detail = await _check_one(turn, c, record.branch if record else turn.env.branch or "", prepared)
        all_ok &= ok
        lines.append(f"[{'PASS' if ok else 'FAIL'}] {c.text}" + (f"\n{detail}" if detail else ""))
    for name, problem in prepared.items():
        if problem is None:
            await discard_leftovers(turn.repos[name])
    return all_ok, "\n".join(lines)


async def discard_leftovers(git: Git) -> None:
    await git("reset", "-q", "--hard")
    await git("clean", "-fdq")


async def is_already_merged(turn: Turn, repo: str, branch: str) -> bool:
    github_repo = turn.rt.reviewed_github_name(repo)
    if github_repo is None or (turn.record and turn.record.base_branch):
        return False
    found = await turn.repos[repo]("ls-remote", "--heads", "origin", f"refs/heads/{branch}")
    tip = found.output.split()[0] if found.output.strip() else None
    merged = [pull for pull in await find_pulls(github_repo, branch, turn.rt.project.repo(repo).branch) if pull.is_merged]
    return any(tip in (None, pull.head) for pull in merged)


def repo_of(turn: Turn, criterion: Criterion) -> str | None:
    return criterion.repo or next((name for name in turn.repos if name != turn.rt.project.context_repo), None)


async def run_criterion(criterion: Criterion, git: Git) -> CommandResult:
    return await run(criterion.command or "true", git.path, timeout=TIMEOUT_SECONDS)


async def _check_one(turn: Turn, c: Criterion, branch: str, prepared: dict[str, str | None]) -> tuple[bool, str]:
    if c.kind == "review":
        return c.checked, "" if c.checked else "not ticked yet: tick it in the plan once the review approves"
    repo_name = repo_of(turn, c)
    git = turn.repos.get(repo_name or "")
    if git is None:
        return False, f"repo {repo_name!r} is not in this workspace"
    if repo_name not in prepared:
        base = (turn.record.base_branch if turn.record else None) or turn.rt.project.repo(repo_name).branch
        prepared[repo_name] = await prepare_repo(git, branch, base, turn.agent.name)
        if prepared[repo_name] and await is_already_merged(turn, repo_name, branch):
            await git("checkout", "-q", "--detach", f"origin/{base}")
            prepared[repo_name] = None
    if prepared[repo_name]:
        return False, prepared[repo_name]
    result = await run_criterion(c, git)
    return result.ok, result.tail
