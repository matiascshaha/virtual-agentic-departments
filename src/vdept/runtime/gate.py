"""What a change passes before it is reported done (R50, R53), the same way for every model provider.

After the agent's run ends, for any reason, the runner itself commits the work, merges the latest main into it, runs
each changed repo's own checks (scripts/check.sh, as it is on main, so editing it in a change does not change the
result) and the code standard's checks, and once they pass, asks a fresh reviewer about the change. What fails goes back to the same session, which is resumed, until the
change passes or ROUNDS tries have not, and then the manager decides. Nothing here depends on the agent calling a
tool, or on a provider's hooks: the agent only decides how to fix what failed.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, replace

from ..git import CommandResult, Git, conflicts_with_main, discard_leftovers, has_unmerged_work, merge_main, run
from ..harness.base import HarnessRequest, HarnessResult
from ..records.base import GITHUB, Task
from .code_review import Problem, Review, describe_change, instructions_for, review_change, reviewed_until, standard_file, suggestions
from .pauses import run_through_limits
from .shared import CHECK_SCRIPT, WHAT_IT_RUNS, Outcome, Turn

ROUNDS = 3  # tries without passing before the manager decides
COPY_THAT_RUNS = "scripts/.check-run-by-vd"  # next to the original, so a script that finds its repo from its own path works
CHECK_MINUTES = 30
STANDARD_CHECK = "checks/check.py"  # in the code-standard skill. It exits 1 when the change adds a problem
STANDARD_MINUTES = 5


@dataclass
class Check:
    repo: str
    main: str  # the name of the repo's main branch
    from_main: bool = True  # False when main has no script, so the one in the change ran
    result: CommandResult | None = None  # None when there is no script in either
    is_required: bool = False  # whether a change without a script fails. It does when no person looks at it before it is on main

    @property
    def failed(self) -> bool:
        return self.is_required if self.result is None else not self.result.ok

    def line(self) -> str:
        if self.result is None:
            to_do = f". Add it: it has to {WHAT_IT_RUNS}" if self.is_required else ""
            return f"- repos/{self.repo}: not checked, there is no {CHECK_SCRIPT} on {self.main} or in the change{to_do}"
        source = f"as on {self.main}" if self.from_main else f"from this change, {self.main} has none"
        return (
            f"- repos/{self.repo}: {CHECK_SCRIPT} ({source}) {'passed' if self.result.ok else f'failed with exit code {self.result.code}'}"
        )


@dataclass
class StandardCheck:
    """The code standard's own checks, on what a change adds to a repo (R38)."""

    repo: str
    result: CommandResult

    @property
    def failed(self) -> bool:
        return self.result.code == 1

    def line(self) -> str:
        said = (self.result.output.strip().splitlines() or ["no output"])[-1]
        ended = "passed" if self.result.ok else "failed" if self.failed else "could not run"
        return f"- repos/{self.repo}: the code standard's checks {ended} ({said})"


async def starting_points(turn: Turn) -> dict[str, str]:
    """Where each repo stands before the task or, when an earlier try pushed work at a pause, where it stood before that."""
    points, before = {}, turn.task.details.get("started_from") or {}
    for name, git in turn.repos.items():
        points[name] = await git.commit_at("HEAD")
        if name in before and await git.contains(before[name]):
            if await has_unmerged_work(git, turn.me.branch, turn.rt.repo(name).branch):
                points[name] = before[name]
        elif not _is_message(turn.task) and (start := await not_handed_in(turn, name)):
            points[name] = start
    return points


def _is_message(task: Task) -> bool:
    """Whether an agent or the person wrote to an agent that had finished, which can be a question. Then only what it changes now is
    handed in. In a second try, what the first one pushed can be on the branch already, so that is handed in too."""
    return task.details.get("from", GITHUB) != GITHUB and task.tries <= 1


async def not_handed_in(turn: Turn, repo: str) -> str | None:
    """Where the work starts that is on the agent's branch, and that was never handed in: an earlier task or try ended before that.
    None when there is no such work."""
    git, branch, main = turn.repos[repo], turn.me.branch, turn.rt.repo(repo).branch
    if not await has_unmerged_work(git, branch, main):
        return None
    pushed = await git.commit_at(f"origin/{branch}")
    handed_in = [p.commit for p in await turn.rt.records.pulls(turn.me.request_id) if (p.repo, p.branch) == (repo, branch)]
    if pushed in handed_in:
        return None
    for commit in reversed(handed_in):
        if await git.contains(commit, pushed):
            return commit
    base = await git("merge-base", f"origin/{main}", pushed, check=False)
    return base.output.strip() if base.ok else None


async def changed_repos(turn: Turn) -> list[str]:
    """The repos with new work since the task started. One where the agent only looked at another branch has none."""
    changed = []
    for name, git in turn.repos.items():
        is_new = await git.commit_at("HEAD") != turn.start[name]
        if is_new and await git.current_branch() != turn.me.branch:
            unpushed = await git("rev-list", "--count", "HEAD", "--not", "--remotes")
            is_new = unpushed.output.strip() != "0"
        if is_new or await git.has_changes():
            changed.append(name)
    return changed


async def make_ready(turn: Turn, repos: list[str], message: str) -> list[str]:
    """Commit each change and merge the latest main into it, so what is checked is what reaches main. Returns what the agent has
    to do first."""
    to_do = []
    for name in repos:
        git, main, here = turn.repos[name], turn.rt.repo(name).branch, await turn.repos[name].current_branch()
        if here != turn.me.branch:
            to_do.append(f"- repos/{name}: your work is on {here}, not on your branch {turn.me.branch}. Move it there.")
            continue
        await git.commit_all(message)
        if files := await merge_main(git, main):
            to_do.append(_conflict(name, main, files))
    return to_do


def _conflict(repo: str, main: str, files: str) -> str:
    return (
        f"- repos/{repo}: your change conflicts with {main}, which has moved on. Run `git merge origin/{main}`, fix the "
        f"files and commit:\n{files}"
    )


async def new_conflicts(turn: Turn, repos: list[str]) -> list[str]:
    """What went into main during the checks and the review can conflict with the change."""
    found = []
    for name in repos:
        git, main = turn.repos[name], turn.rt.repo(name).branch
        if files := await conflicts_with_main(git, main):
            found.append(_conflict(name, main, files))
    return found


async def run_script(git: Git, script: str) -> CommandResult:
    path = git.path / COPY_THAT_RUNS
    path.parent.mkdir(exist_ok=True)
    try:
        path.write_text(script)
        path.chmod(0o755)
        # Through sh, so an interpreter this machine does not have is a failed check and not a crash.
        command = ["sh", "-c", 'exec "$0"', str(path)] if script.startswith("#!") else ["sh", str(path)]
        return await run(command, git.path, timeout=CHECK_MINUTES * 60)
    finally:
        path.unlink(missing_ok=True)


async def run_checks(turn: Turn, repos: list[str]) -> list[Check | StandardCheck]:
    """Each repo's own checks and the code standard's, run on the committed work by the runner and not the agent."""
    checks: list[Check | StandardCheck] = []
    standard = standard_file(turn.rt.skills_of(turn.agent.name), STANDARD_CHECK)
    for name in repos:
        git, main = turn.repos[name], turn.rt.repo(name).branch
        script, own = await git.file_at(f"origin/{main}", CHECK_SCRIPT), git.path / CHECK_SCRIPT
        from_main = bool(script)
        if not script and own.is_file():
            script = own.read_text()
        result = await run_script(git, script) if script else None
        checks.append(Check(name, main, from_main, result, is_required=turn.rt.project.merged_by == "vd"))
        await discard_leftovers(git)  # what the checks made is not part of the change
        if standard:
            command = [sys.executable, str(standard), "--since", f"origin/{main}", str(git.path)]
            checks.append(StandardCheck(name, await run(command, git.path, timeout=STANDARD_MINUTES * 60)))
    return checks


@dataclass
class Try:
    """What one try found."""

    to_do: list[str] = field(default_factory=list)  # what has to happen first, such as fixing a conflict with main
    checks: list[Check | StandardCheck] = field(default_factory=list)
    review: Review | None = None  # None when something before it failed, so the review did not run

    @property
    def passed(self) -> bool:
        return not self.to_do and self.review is not None and self.review.passed

    @property
    def is_unreviewed(self) -> bool:
        """The review could not run, which nothing that the agent does can fix."""
        return self.review is not None and self.review.verdict is None

    @property
    def problems(self) -> list[Problem]:
        return self.review.verdict.problems if self.review and self.review.verdict else []


async def try_change(turn: Turn, task: Task, repos: list[str], earlier: list[Problem], reply: str) -> Try:
    """Merge main in, run the checks, and then the review."""
    if to_do := await make_ready(turn, repos, f"{turn.me.label}: {task.id} (work left uncommitted)"):
        return Try(to_do)
    this = Try(checks=await run_checks(turn, repos))
    if any(c.failed for c in this.checks):
        return this
    pulls = await turn.rt.records.pulls(turn.me.request_id)
    passed = {p.repo: p.commit for p in pulls if p.branch == turn.me.branch and p.status == "open"}
    mains = {name: turn.rt.repo(name).branch for name in repos}
    since = {name: await reviewed_until(turn.repos[name], main, passed.get(name)) for name, main in mains.items()}
    diff, rules = await describe_change(turn.repos, since), await instructions_for(turn.repos, since, mains)
    this.review = await review_change(turn, task, diff, earlier, "\n".join(c.line() for c in this.checks), reply, rules)
    if this.passed:
        this.to_do = await new_conflicts(turn, repos)
    return this


def feedback(this: Try, tries: int, again: str = "call finish_task again", then: str = "your manager decides") -> str:
    """What the agent that made the change is told, so it can fix it."""
    limit = f"After {ROUNDS} tries without passing, {then}."
    if this.to_do:
        return "\n".join([f"Your change is not ready yet (try {tries} of {ROUNDS}):", *this.to_do, f"Then {again}. {limit}"])
    if this.review is None:
        lines = [f"Your change does not pass its checks yet (try {tries} of {ROUNDS}). The runner ran them itself:"]
        for check in this.checks:
            lines.append(check.line())
            if check.failed and check.result:
                lines.append(f"  Output:\n{check.result.tail}")
        lines.append(
            f"Fix your change so they pass. Where {CHECK_SCRIPT} is run as on the main branch, editing it changes nothing. "
            "The code standard's checks block only what your change adds: leave the problems marked old. "
            f"Then {again}. {limit}"
        )
        return "\n".join(lines)
    lines = [f"Your change passes its checks, but the code review found problems that block it (try {tries} of {ROUNDS}):"]
    lines += [f"- {p.kind}: {p.what}\n  Evidence: {p.evidence}" for p in this.problems]
    lines.append(f"Fix them, then {again}. If you think a problem is wrong, say why in your summary: the next review reads it. {limit}")
    return "\n".join(lines) + suggestions(this.review)


def in_words(last: Try, tries: int) -> str:
    """What the report and the pull request add: the checks the runner ran, and the review."""
    review, lines = last.review, []
    if last.checks:
        lines = ["Checks the runner ran on this change:", *(c.line() for c in last.checks)]
        lines += [f"  Output:\n{c.result.tail}" for c in last.checks if c.failed and c.result]
    if last.to_do:
        lines += ["The change is not ready:", *last.to_do]
    elif last.is_unreviewed:
        lines.append(f"The code review could not run ({review.error}), so this change was not reviewed.")
    elif review is not None and review.passed:
        lines.append(f"The code review passed (try {tries} of {ROUNDS}).")
    elif review is not None:
        lines += ["The code review found problems that are not fixed:"]
        lines += [f"- {p.kind}: {p.what} ({p.evidence})" for p in last.problems]
    return "\n".join(lines) + (suggestions(review) if review is not None else "")


async def until_it_passes(turn: Turn, request: HarnessRequest, result: HarnessResult) -> HarnessResult:
    """Check and review a change that is done, and give its agent what fails, until it passes or ROUNDS tries have not.
    A change whose review cannot run does not pass either, and then the manager decides at once.

    Returns the agent's last result, with the cost of all its runs. Sets turn.outcome to what is reported, and turn.passed to
    the repos whose change may go to main.
    """
    task, tries, spent, last, repos = turn.task, 0, result.cost_usd, None, []
    while not result.is_error and (turn.outcome is None or turn.outcome.status == "done"):
        repos = await changed_repos(turn)
        if not repos:
            break  # an answer or an investigation: nothing to check
        tries += 1
        reply = (turn.outcome.summary if turn.outcome else result.text) if tries > 1 else ""
        last = await try_change(turn, task, repos, last.problems if last else [], reply)
        if last.passed or last.is_unreviewed or tries == ROUNDS:
            break
        turn.outcome = None
        request = replace(request, prompt=feedback(last, tries), resume=True)
        result = await run_through_limits(turn, request, task.id)
        spent = None if spent is None or result.cost_usd is None else spent + result.cost_usd
    if result.is_error or last is None:
        return result
    outcome = turn.outcome or Outcome("done", result.text or "(no summary)")
    turn.passed = repos if last.passed else []
    end = ""
    is_up_to_manager = not last.passed and (last.is_unreviewed or tries == ROUNDS)
    if is_up_to_manager:
        why = "Nobody but its author has checked it, so" if last.is_unreviewed else f"After {ROUNDS} tries without passing,"
        end = f"\n{why} you decide: give it back with better instructions, or open its pull request as it is with open_pull_request."
    elif not last.passed:
        end = "\nThe worker stopped before this was fixed."
    status = "blocked" if is_up_to_manager else outcome.status
    turn.outcome = replace(outcome, status=status, summary=f"{outcome.summary}\n\n{in_words(last, tries)}{end}")
    return replace(result, cost_usd=spent)
