"""What a change passes before it is reported done (R50), the same way for every model provider.

After the agent's run ends, for any reason, the runner itself runs each changed repo's own checks
(scripts/check.sh, as it is on the base branch, so a change cannot weaken its own checks), and once they pass,
asks a fresh reviewer about the change. What fails goes back to the same session, which is resumed, until the
change passes or ROUNDS tries have not, and then the manager decides. Nothing here depends on the agent calling a
tool, or on a provider's hooks: the agent only decides how to fix what failed.
"""

from __future__ import annotations

import stat
from dataclasses import dataclass, replace

from ..git import CommandResult, Git, run
from ..harness.base import HarnessRequest, HarnessResult
from ..records.base import Task
from .code_review import Problem, Review, describe_change, review_change, suggestions
from .shared import Outcome, Turn, run_agent

ROUNDS = 3  # tries without passing before the manager decides
CHECK_SCRIPT = "scripts/check.sh"
CHECK_MINUTES = 30


@dataclass
class Check:
    repo: str
    base: str
    result: CommandResult | None  # None when the repo has no check script on its base branch

    @property
    def failed(self) -> bool:
        return self.result is not None and not self.result.ok

    def line(self) -> str:
        if self.result is None:
            return f"- repos/{self.repo}: no {CHECK_SCRIPT} on {self.base}, so nothing was checked"
        return f"- repos/{self.repo}: {CHECK_SCRIPT} (as on {self.base}) {'passed' if self.result.ok else f'failed with exit code {self.result.code}'}"


async def changed_repos(repos: dict[str, Git], start: dict[str, str]) -> list[str]:
    changed = []
    for name, git in repos.items():
        moved = (await git("rev-parse", "HEAD")).output.strip() != start[name]
        if moved or await git.has_changes():
            changed.append(name)
    return changed


async def run_checks(turn: Turn, repos: list[str]) -> list[Check]:
    """Each repo's own checks, run on the work as it is now, committed or not, by the runner and not the agent."""
    checks = []
    for name in repos:
        git = turn.repos[name]
        base = turn.me.base_branch or turn.rt.project.repo(name).branch
        script = await git.file_at(f"origin/{base}", CHECK_SCRIPT)
        if not script:
            checks.append(Check(name, base, None))
            continue
        path = turn.workspace / "checks" / f"{name}.sh"  # outside the repo, so the agent's copy is not the one run
        path.parent.mkdir(exist_ok=True)
        path.write_text(script)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        command = [str(path)] if script.startswith("#!") else ["sh", str(path)]
        checks.append(Check(name, base, await run(command, git.path, timeout=CHECK_MINUTES * 60)))
    return checks


def checks_failed_prompt(checks: list[Check], tries: int) -> str:
    lines = [f"Your change does not pass its repo's checks yet (try {tries} of {ROUNDS}). The runner ran them itself:"]
    for check in checks:
        lines.append(check.line())
        if check.failed:
            lines.append(f"  Output:\n{check.result.tail}")
    lines.append(
        f"Fix your change so they pass; you cannot change what they check, since {CHECK_SCRIPT} is run as it is on the base "
        f"branch. Then call finish_task again. After {ROUNDS} tries without passing, your manager decides."
    )
    return "\n".join(lines)


def review_failed_prompt(review: Review, tries: int) -> str:
    assert review.verdict is not None
    lines = [f"Your change passes its checks, but the code review found problems that block it (try {tries} of {ROUNDS}):"]
    lines += [f"- {p.kind}: {p.what}\n  Evidence: {p.evidence}" for p in review.verdict.problems]
    lines.append(
        "Fix them, then call finish_task again. If you think a problem is wrong, say why in your summary: the next review "
        f"reads it. After {ROUNDS} tries without passing, your manager decides."
    )
    return "\n".join(lines) + suggestions(review)


@dataclass
class Try:
    """What the last try found."""

    checks: list[Check]
    review: Review | None = None  # None when the checks failed, so the review did not run

    @property
    def passed(self) -> bool:
        return not any(c.failed for c in self.checks) and (self.review is None or self.review.verdict is None or self.review.passed)


def for_the_manager(last: Try, tries: int) -> str:
    """What the worker's report adds: the checks the runner ran, and the review."""
    lines = ["Checks the runner ran on this change:", *(c.line() for c in last.checks)]
    review = last.review
    if any(c.failed for c in last.checks):
        lines += [f"  Output:\n{c.result.tail}" for c in last.checks if c.failed]
    elif review is not None and review.verdict is None:
        lines.append(f"The code review could not run ({review.error}), so this change was not reviewed.")
    elif review is not None and review.passed:
        lines.append(f"The code review passed (try {tries} of {ROUNDS}).")
    elif review is not None:
        lines += ["The code review found problems that are not fixed:"]
        lines += [f"- {p.kind}: {p.what} ({p.evidence})" for p in review.verdict.problems]
    if not last.passed:
        lines.append(
            f"After {ROUNDS} tries without passing, you decide whether this is done."
            if tries == ROUNDS
            else "The worker stopped before this was fixed."
        )
    return "\n\n" + "\n".join(lines) + (suggestions(review) if review is not None else "")


async def until_it_passes(turn: Turn, request: HarnessRequest, task: Task, start: dict[str, str], result: HarnessResult) -> HarnessResult:
    """Check and review a change that is done, and give its agent what fails, until it passes or ROUNDS tries have not.

    Returns the agent's last result, with the cost of all its runs, and sets turn.outcome to what is reported.
    """
    tries, spent, last, earlier = 0, result.cost_usd, None, list[Problem]()
    while not result.is_error and (turn.outcome is None or turn.outcome.status == "done"):
        repos = await changed_repos(turn.repos, start)
        if not repos:
            break  # an answer or an investigation: nothing to check
        tries += 1
        last = Try(await run_checks(turn, repos))
        if any(c.failed for c in last.checks):
            feedback = checks_failed_prompt(last.checks, tries)
        else:
            diff, new_files = await describe_change(turn.repos, start)
            reply = turn.outcome.summary if turn.outcome else result.text
            last.review = await review_change(
                turn, task, diff, new_files, earlier, "\n".join(c.line() for c in last.checks), reply if tries > 1 else ""
            )
            if last.review.verdict is None or last.review.passed:
                break
            earlier = last.review.verdict.problems
            feedback = review_failed_prompt(last.review, tries)
        if tries == ROUNDS:
            break
        turn.outcome = None
        request = replace(request, prompt=feedback, resume=True)
        result = await run_agent(turn, request, task.id)
        spent = None if spent is None or result.cost_usd is None else spent + result.cost_usd
    if result.is_error or last is None:
        return result
    outcome = turn.outcome or Outcome("done", result.text or "(no summary)")
    status = "blocked" if tries == ROUNDS and not last.passed else outcome.status
    turn.outcome = Outcome(status, outcome.summary + for_the_manager(last, tries))
    return replace(result, cost_usd=spent)
