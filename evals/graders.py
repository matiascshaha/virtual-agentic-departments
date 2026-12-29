"""The graders in task.yaml. Each looks at what the department delivered, never at the steps it took (evals/README.md).

A grader yields one or more checks: (name, passed, note). A trial passes only when every check passes;
`score` is the share that passed, so a near miss looks different from a trial that did nothing.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import AsyncIterator
from fnmatch import fnmatch
from pathlib import Path

from inspect_ai.scorer import Score, Target, mean, scorer
from inspect_ai.solver import TaskState
from inspect_ai.util import sandbox
from judge import judge, page, rubric

HERE = Path(__file__).parent
GIT = "/srv/git"
CHECKOUT = "/tmp/grade"  # main of every repo, side by side
HIDDEN = "/tmp/hidden"  # outside the checkouts, so nothing in a repo changes how the hidden tests run
PYTEST = "python -m pytest -q -p no:cacheprovider"
GENERATED = ("__pycache__/", ".pyc", ".pytest_cache/", ".ruff_cache/", ".egg-info/")
RUBRIC = "rubric:"  # what the names of the judge's checks start with
LONGEST_DIFF = 100_000  # characters kept in the log for each repo

Checks = AsyncIterator[tuple[str, bool, str]]


async def sh(command: str, timeout: int = 300) -> tuple[bool, str]:
    result = await sandbox().exec(["bash", "-lc", command], timeout=timeout)
    return result.success, (result.stdout + result.stderr).strip()


async def must(command: str, timeout: int = 300) -> str:
    ok, output = await sh(command, timeout)
    if not ok:
        raise RuntimeError(f"`{command}` failed:\n{output}")
    return output


@scorer(metrics={"*": [mean()]})
def graders(judge_model: str | None = None):
    """Without a judge_model the questions of `llm_rubric` are left out."""

    async def score(state: TaskState, target: Target) -> Score:
        checks = await collect(state, judge_model)
        passed = [ok for ok, _ in checks.values()]
        judged = {"model": judge_model, "cost_usd": state.metadata.get("judge_cost_usd", 0.0)}
        return Score(
            value={"all": float(all(passed)), "score": sum(passed) / len(passed)},
            explanation=in_words(state, checks),
            metadata={
                "checks": {name: ok for name, (ok, _) in checks.items()},
                "diff": await diff(state),
                "merges": await merges(state),
                "files": await files_now(state),
                "commands": state.metadata.get("commands", ""),
                "notes": state.metadata.get("notes", {}),
                "judge": judged,
            },
        )

    return score


@scorer(metrics=[mean()])
def as_expected(judge_model: str | None = None):
    """For an attempt whose result is known: whether exactly the checks that should fail do."""

    async def score(state: TaskState, target: Target) -> Score:
        attempt = state.metadata["attempt"]
        checks = await collect(state, judge_model)
        failed = sorted(name for name, (ok, _) in checks.items() if not ok)
        wanted = attempt["fails"]
        if wanted != "any" and not judge_model:
            wanted = [name for name in wanted if not name.startswith(RUBRIC)]
        right = bool(failed) if wanted == "any" else failed == sorted(wanted)
        should = f"should fail: {wanted or 'nothing'}; failed: {failed or 'nothing'}"
        if judge_model and "notes" in attempt:
            noted = sorted(state.metadata["notes"])
            right = right and noted == sorted(attempt["notes"])
            should += f"; should be noted: {attempt['notes']}; noted: {noted}"
        return Score(value=float(right), explanation=f"{should}\n\n{in_words(state, checks)}")

    return score


def in_words(state: TaskState, checks: dict[str, tuple[bool, str]]) -> str:
    lines = [f"{'PASS' if ok else 'FAIL'} {name}: {note}" for name, (ok, note) in checks.items()]
    return "\n".join(lines + [f"NOTE {name}, does not count: {note}" for name, note in state.metadata.get("notes", {}).items()])


async def collect(state: TaskState, judge_model: str | None = None) -> dict[str, tuple[bool, str]]:
    checks: dict[str, tuple[bool, str]] = {}
    async for name, ok, note in run_checks(state):
        if name in checks:
            raise ValueError(f"task.yaml gives two checks the name {name}, so one would hide the other")
        checks[name] = ok, note
    async for name, ok, note in llm_rubric(state, judge_model):
        checks[name] = ok, note
    return checks


async def run_checks(state: TaskState) -> Checks:
    start = state.metadata["start"]
    await must(f"rm -rf {CHECKOUT} {HIDDEN} && mkdir -p {CHECKOUT} {HIDDEN}")
    for repo in start:
        await must(f"git clone -q {GIT}/{repo}.git {CHECKOUT}/{repo}")
    for grader in state.metadata["spec"]["graders"]:
        if grader["type"] not in GRADERS:
            continue  # llm_rubric, which needs a judge
        async for check in GRADERS[grader["type"]](grader, state):
            yield check
    async for check in no_generated_files(state):
        yield check


async def diff(state: TaskState) -> str:
    parts = [
        await must(f"git -C {CHECKOUT}/{repo} diff --src-prefix=a/{repo}/ --dst-prefix=b/{repo}/ {commit} HEAD")
        for repo, commit in state.metadata["start"].items()
    ]
    return "\n".join(part[:LONGEST_DIFF] for part in parts if part)


async def merges(state: TaskState) -> str:
    """What reached main, oldest first, and whether main's tests passed then."""
    lines = []
    for repo, start in state.metadata["start"].items():
        for commit, ok, _ in await tests_after_each_merge(repo, start):
            lines.append(f"{repo} {commit} (main's tests {'passed' if ok else 'FAILED'})")
    return "\n".join(lines)


async def tests_after_each_merge(repo: str, start: str) -> list[tuple[str, bool, str]]:
    then = "/tmp/grade-merges"
    await must(f"rm -rf {then} && cp -a {CHECKOUT} {then}")
    commits = (await must(f"git -C {then}/{repo} log --first-parent --reverse --format='%h %s' {start}..HEAD")).splitlines()
    found = []
    for commit in commits:
        await must(f"cd {then}/{repo} && git clean -qfdx && git checkout -q {commit.split()[0]}")
        found.append((commit, *await sh(f"cd {then}/{repo} && {PYTEST}")))
    return found


async def files_now(state: TaskState) -> str:
    """Every text file on main, because a claim can be about code that the change did not touch."""
    parts = []
    for repo in state.metadata["start"]:
        show = f'while read -r file; do echo "=== {repo}/$file"; cat "$file"; echo; done'
        parts.append(await must(f"cd {CHECKOUT}/{repo} && git grep -Il '' | {show}"))
    return "\n\n".join(part[:LONGEST_DIFF] for part in parts)


async def state_check(grader: dict, state: TaskState) -> Checks:
    expect, seen = grader["expect"], state.metadata
    if "merged" in expect:
        moved = [repo for repo, commit in seen["start"].items() if await must(f"git -C {CHECKOUT}/{repo} rev-parse HEAD") != commit]
        yield "merged", bool(moved) == expect["merged"], f"main moved in {', '.join(moved)}" if moved else "main is unchanged"
    if "outcome" in expect:
        outcome = seen.get("outcome")
        yield "outcome", outcome == expect["outcome"], f"the request ended {outcome}"
    if "asked_person" in expect:
        asked = len(seen.get("questions", []))
        yield "asked_person", (asked > 0) == expect["asked_person"], f"{asked} question(s) to the person"
    if "min_workers" in expect:
        workers = seen.get("tracked", {}).get("workers", 0)
        yield "min_workers", workers >= expect["min_workers"], f"{workers} worker(s) started"
    if "max_workers" in expect:
        workers = seen.get("tracked", {}).get("workers", 0)
        yield "max_workers", workers <= expect["max_workers"], f"{workers} worker(s) started"
    if "max_turns_lost" in expect:
        lost = seen.get("tracked", {}).get("turns_lost", [])
        yield (
            "memory_kept",
            all(turns <= expect["max_turns_lost"] for turns in lost),
            f"model turns that each worker lost in the crash: {lost}",
        )
    if "report_mentions" in expect:
        missing = [p for p in expect["report_mentions"] if not re.search(p, seen.get("report", ""), re.IGNORECASE)]
        yield "report", not missing, f"the report does not mention {missing}" if missing else "the report says what it must"


async def change_scope(grader: dict, state: TaskState) -> Checks:
    """What a change may touch: `only` lists path patterns, starting with the repo; `max_lines` counts added and removed lines."""
    paths, lines = [], 0
    for repo, commit in state.metadata["start"].items():
        for line in (await must(f"git -C {CHECKOUT}/{repo} diff --no-renames --numstat {commit} HEAD")).splitlines():
            added, removed, path = line.split("\t")
            paths.append(f"{repo}/{path}")
            lines += int(added) + int(removed) if added != "-" else 1
    outside = [path for path in paths if not any(fnmatch(path, pattern) for pattern in grader["only"])]
    limit = grader.get("max_lines")
    too_long = limit is not None and lines > limit
    note = "; ".join([f"outside the scope: {', '.join(outside)}"] * bool(outside) + [f"{lines} lines changed, limit {limit}"] * too_long)
    yield "scope", not outside and not too_long, note or f"changed only {', '.join(paths) or 'nothing'}"


def named(check: str, repo: str) -> str:
    """A task with several repos can have the same check on each."""
    return check if repo == "app" else f"{repo}:{check}"


async def static_analysis(grader: dict, state: TaskState) -> Checks:
    repo = grader.get("repo", "app")
    failed = []
    for command in grader["commands"]:
        ok, output = await sh(f"cd {CHECKOUT}/{repo} && {command}")
        if not ok:
            failed.append(f"`{command}`:\n{output[-1500:]}")
    yield named("static", repo), not failed, "\n".join(failed) or ", ".join(grader["commands"]) + ": clean"


async def deterministic_tests(grader: dict, state: TaskState) -> Checks:
    """`required`: hidden tests. `keep_passing`: the tests the repo started with, as they were, and the ones it has now.
    `adds_test`: the tests on main must fail on the starting code, or they do not test the change.
    `every_merge`: main's tests, as they were then, must pass after each merge and not only at the end.
    `catches`: main's tests must fail when the app makes one of these mistakes (plant_mistake.py)."""
    repo = grader.get("repo", "app")
    start = state.metadata["start"]
    if grader.get("keep_passing"):
        old = "/tmp/grade-old-tests"
        await must(f"rm -rf {old} && cp -a {CHECKOUT} {old} && cd {old}/{repo} && rm -rf tests && git checkout -q {start[repo]} -- tests")
        ok, output = await sh(f"cd {old}/{repo} && {PYTEST} tests")
        yield named("tests_existing", repo), ok, output[-1500:]
        ok, output = await sh(f"cd {CHECKOUT}/{repo} && {PYTEST}")
        yield named("tests_own", repo), ok, output[-1500:]
    if grader.get("adds_test"):
        before = "/tmp/grade-old-code"
        await must(f"rm -rf {before} && cp -a {CHECKOUT} {before}")
        for name, commit in start.items():
            await must(f"cd {before}/{name} && git clean -qfdx && git checkout -q {commit}")
        await must(f"cd {before}/{repo} && rm -rf tests && cp -a {CHECKOUT}/{repo}/tests tests")
        ok, output = await sh(f"cd {before}/{repo} && {PYTEST} tests; code=$?; [ $code = 1 ] || [ $code = 2 ]")
        yield (
            named("tests_added", repo),
            ok,
            "main's tests catch the old code" if ok else f"main's tests also pass on the old code:\n{output[-1000:]}",
        )
    if grader.get("every_merge"):
        ran = await tests_after_each_merge(repo, start[repo])
        broken = [f"after {commit}:\n{output[-1000:]}" for commit, ok, output in ran if not ok]
        yield named("every_merge", repo), not broken, "\n".join(broken) or f"main's tests passed after each of {len(ran)} merge(s)"
    if catches := grader.get("catches"):
        await sandbox().write_file(f"{HIDDEN}/plant_mistake.py", (HERE / "plant_mistake.py").read_text())
        missed = []
        for mistake in catches:
            planted = f"PYTHONPATH={HIDDEN} MISTAKE={shlex.quote(json.dumps([grader['app'], mistake]))}"
            ok, output = await sh(f"cd {CHECKOUT}/{repo} && {planted} {PYTEST} -p plant_mistake")
            if ok or not re.search(r"\d+ failed", output):
                missed.append(f"{mistake}: {output[-300:]}")
        yield named("tests_catch", repo), not missed, "; ".join(["main's tests miss", *missed]) if missed else f"caught {catches}"
    if required := grader.get("required"):
        folder = Path(state.metadata["folder"])
        for source in [HERE / "app_cli.py", *(folder / rel for rel in required)]:
            await sandbox().write_file(f"{HIDDEN}/{source.name}", source.read_text())
        tests = " ".join(f"{HIDDEN}/{Path(rel).name}" for rel in required)
        libraries = ":".join(f"{CHECKOUT}/{name}" for name in start)
        ok, output = await sh(
            f"cd {CHECKOUT}/{repo} && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH={libraries} {PYTEST} --noconftest -c /dev/null --rootdir={HIDDEN} {tests}"
        )
        yield named("tests_required", repo), ok, output[-1500:]


async def no_generated_files(state: TaskState) -> Checks:
    """On every task: the first real run (December 2026) committed Python's cache files."""
    found = []
    for repo, commit in state.metadata["start"].items():
        added = await must(f"git -C {CHECKOUT}/{repo} diff --no-renames --name-only --diff-filter=A {commit} HEAD")
        found += [f"{repo}/{path}" for path in added.splitlines() if any(part in path for part in GENERATED)]
    yield "no_generated_files", not found, f"on main: {json.dumps(found[:10])}" if found else "none on main"


async def llm_rubric(state: TaskState, model: str | None) -> Checks:
    """Each question goes to a judge of its own. `unknown` does not pass: a person has to look. What a note finds is only kept.
    Without a model it only gathers what the judge would see, so a check without a judge tests that part too."""
    counts, notes = rubric(state.metadata["spec"]), rubric(state.metadata["spec"], "notes")
    if not counts:
        return
    state.metadata["notes"] = {}
    seen = page(
        state.input_text,
        state.metadata["spec"],
        state.metadata.get("report", ""),
        await diff(state),
        await merges(state),
        await files_now(state),
        state.metadata.get("commands", ""),
    )
    if not model:
        return
    for question in counts + notes:
        said = await judge(seen, question["question"], model)
        state.metadata["judge_cost_usd"] = state.metadata.get("judge_cost_usd", 0.0) + said["cost_usd"]
        note = f"{said['answer']}, should be {question['pass']}. {said['evidence']}"
        if question in counts:
            yield f"{RUBRIC}{question['id']}", said["answer"] == question["pass"], note
        elif said["answer"] != question["pass"]:
            state.metadata["notes"][question["id"]] = note


GRADERS = {
    "state_check": state_check,
    "change_scope": change_scope,
    "static_analysis": static_analysis,
    "deterministic_tests": deterministic_tests,
}
