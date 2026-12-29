from __future__ import annotations

from ..git import CommandResult, Git, commit_work, discard_leftovers, run
from .plan import Criterion, parse_criteria, plan_file
from .shared import Turn

TIMEOUT_SECONDS = 1800


async def check_out_main(git: Git, branch: str, main: str, agent: str) -> str | None:
    """Commit the manager's own work on its branch, then check out the latest main, where every merged piece is."""
    if await git.current_branch() == branch:
        await commit_work(git, branch, main, f"{agent}: work before checking the criteria")
    elif await git.has_changes():
        return f"the repo is not on your branch {branch}, and has changes that are not committed"
    await git("fetch", "-q", "origin")
    if not await git.remote_branch_exists(main):
        return f"{main} does not exist on the remote yet"
    await git("checkout", "-q", "--detach", f"origin/{main}")
    return None


async def check_criteria(turn: Turn) -> tuple[bool, str]:
    path = plan_file(turn)
    if not path.exists():
        return False, "No plan file yet."
    criteria = [c for c in parse_criteria(path.read_text()) if c.kind in ("run", "review")]
    if not criteria:
        return False, "The plan has no run or review criteria. Add them to its '## Success criteria' checklist."
    lines, all_ok = [], True
    # Every repo first, because a command can use the other repos too, at ../<repo>.
    names = dict.fromkeys(repo_of(turn, c) for c in criteria if c.kind == "run")
    prepared = {
        name: await check_out_main(turn.repos[name], turn.me.branch, turn.rt.repo(name).branch, turn.agent.name)
        for name in names
        if name in turn.repos
    }
    for c in criteria:
        ok, detail = await _check_one(turn, c, prepared)
        all_ok &= ok
        lines.append(f"[{'PASS' if ok else 'FAIL'}] {c.text}" + (f"\n{detail}" if detail else ""))
    for name, problem in prepared.items():
        if problem is None:
            await discard_leftovers(turn.repos[name])
            await turn.repos[name]("checkout", "-q", turn.me.branch)
    return all_ok, "\n".join(lines)


def repo_of(turn: Turn, criterion: Criterion) -> str | None:
    if turn.rt.project.github_org:
        return criterion.repo
    return criterion.repo or next((name for name in turn.repos if name != turn.rt.project.context_repo), None)


async def run_criterion(criterion: Criterion, git: Git) -> CommandResult:
    return await run(criterion.command or "true", git.path, timeout=TIMEOUT_SECONDS)


async def _check_one(turn: Turn, c: Criterion, prepared: dict[str, str | None]) -> tuple[bool, str]:
    if c.kind == "review":
        return c.checked, "" if c.checked else "not ticked yet: tick it in the plan once the review approves"
    repo_name = repo_of(turn, c)
    git = turn.repos.get(repo_name or "")
    if git is None and turn.rt.project.github_org:
        return (
            False,
            f"{repo_name} is not open: call open_repo first, for one of the project's code repos"
            if repo_name
            else "name its repo: 'run <repo>: <command>'",
        )
    if git is None:
        return False, f"repo {repo_name!r} is not in this workspace"
    if prepared[repo_name]:
        return False, prepared[repo_name]
    result = await run_criterion(c, git)
    return result.ok, result.tail
