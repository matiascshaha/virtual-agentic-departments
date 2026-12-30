"""What a run of the department eval says, task by task, on one screen.

    python evals/summary.py LOG                    the results
    python evals/summary.py LOG --baseline OLD     with an earlier run next to it

LOG is a file in logs/, or `latest`. Ends with exit code 1 when a regression task did not pass every trial, or, for a
log of check_graders, when an attempt did not go as expected.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log

TRACKED = ("seconds", "cost_usd", "turns", "tool_calls", "output_tokens", "workers", "manager_context", "questions")
COMPARED = ("seconds", "cost_usd", "workers", "manager_context")  # an earlier run's are shown too
SHOWN = {"seconds": "{:.0f} s", "cost_usd": "${:.2f}", "manager_context": "{:,.0f}"}
FEW_TRIALS = 3  # before a task that never passes looks broken
ENOUGH_TRIALS = 5  # before a task that always passes is worth moving to the regression suite


@dataclass
class TaskResult:
    suite: str
    passed: list[bool] = field(default_factory=list)  # one for each trial that could be graded
    scores: list[float] = field(default_factory=list)
    failed_checks: Counter[str] = field(default_factory=Counter)
    notes: list[str] = field(default_factory=list)  # what the judge saw that does not count
    outcomes: Counter[str] = field(default_factory=Counter)
    tracked: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    broken: list[str] = field(default_factory=list)  # trials that the eval itself could not finish
    run_errors: Counter[str] = field(default_factory=Counter)
    skills: Counter[str] = field(default_factory=Counter)  # in how many trials a manager read each

    @property
    def always_passed(self) -> bool:
        return bool(self.passed) and all(self.passed) and not self.broken

    @property
    def rate(self) -> float | None:
        return sum(self.passed) / len(self.passed) if self.passed else None


def results_of(log: EvalLog) -> dict[str, TaskResult]:
    results: dict[str, TaskResult] = {}
    for sample in log.samples or []:
        task = results.setdefault(str(sample.id), TaskResult(sample.metadata["suite"]))
        score = (sample.scores or {}).get("graders")
        if sample.error or score is None:
            task.broken.append(sample.error.message.strip().splitlines()[-1][:200] if sample.error else "it has no score")
            continue
        task.passed.append(score.value["all"] == 1)
        task.scores.append(score.value["score"])
        task.failed_checks.update(name for name, ok in score.metadata["checks"].items() if not ok)
        task.notes += [f"{name}: {note}" for name, note in score.metadata.get("notes", {}).items()]
        task.outcomes[str(sample.metadata.get("outcome"))] += 1
        tracked = sample.metadata.get("tracked", {})
        for name in TRACKED:
            if name in tracked:
                task.tracked[name].append(tracked[name])
        task.run_errors.update(tracked.get("run_errors", []))
        task.skills.update(tracked.get("manager_skills", []))
    return results


def table(results: dict[str, TaskResult], baseline: dict[str, TaskResult]) -> str:
    head = [
        "TASK",
        "PASSED",
        *(["BEFORE"] if baseline else []),
        "SCORE",
        "TIME",
        "COST",
        "TURNS",
        "TOOLS",
        "OUT TOKENS",
        "WORKERS",
        "MANAGER'S CONTEXT",
        "ASKED",
    ]
    rows = []
    for name, task in results.items():
        before = [percent(baseline[name].rate) if name in baseline else "new"] if baseline else []
        old = baseline.get(name)
        numbers = [compared(task, old if key in COMPARED else None, key) for key in TRACKED]
        score = f"{sum(task.scores) / len(task.scores):.2f}" if task.scores else "-"
        rows.append([name, f"{sum(task.passed)}/{len(task.passed)}", *before, score, *numbers])
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in [head, *rows])


def compared(task: TaskResult, old: TaskResult | None, key: str) -> str:
    """The middle value of the trials, and the earlier run's behind it."""
    now, before = middle(task, key), middle(old, key) if old else "-"
    return now if before == "-" else f"{now} (was {before})"


def middle(task: TaskResult, key: str) -> str:
    values = task.tracked.get(key)
    return SHOWN.get(key, "{:.0f}").format(median(values)) if values else "-"


def percent(rate: float | None) -> str:
    return "-" if rate is None else f"{rate:.0%}"


def totals(results: dict[str, TaskResult]) -> str:
    graded = [task for task in results.values() if task.passed]
    if not graded:
        return "no trial could be graded"
    trials = [passed for task in graded for passed in task.passed]
    return (
        f"{sum(trials)} of {len(trials)} trials passed. "
        f"At least once (pass@k): {sum(any(task.passed) for task in graded)} of {len(graded)} tasks. "
        f"Every time (pass^k): {sum(all(task.passed) for task in graded)} of {len(graded)}."
    )


def what_to_look_at(results: dict[str, TaskResult]) -> list[str]:
    lines = []
    for name, task in results.items():
        if task.failed_checks:
            failed = ", ".join(f"{check} ({count}x)" for check, count in task.failed_checks.most_common())
            ended = ", ".join(f"{outcome} {count}x" for outcome, count in task.outcomes.most_common())
            lines.append(f"{name} failed {failed}; the request ended {ended}")
        if len(task.passed) >= FEW_TRIALS and not any(task.passed):
            lines.append(f"{name} never passed: read a transcript, because the task itself may be broken or unclear")
        if task.suite == "capability" and task.always_passed and len(task.passed) >= ENOUGH_TRIALS:
            lines.append(f"{name} always passed in {len(task.passed)} trials: move it to the regression suite")
        lines += [f"{name}, does not count, {note[:300]}" for note in task.notes]
        lines += [f"{name}, not graded: {problem}" for problem in task.broken]
        lines += [f"{name}, a run failed {count}x: {error[:200]}" for error, count in task.run_errors.most_common(3)]
    hill = [task for task in results.values() if task.suite == "capability"]
    if hill and all(task.always_passed for task in hill):
        lines.append("Every capability task passed every time, so this suite no longer shows progress: add harder tasks")
    return lines


def who_read(skill: str, results: dict[str, TaskResult]) -> str:
    """A trial in which no manager read the skill says nothing about it."""
    trials = [f"- {name}: {task.skills[skill]} of {len(task.passed)} trials" for name, task in results.items()]
    return "\n".join([f"A MANAGER READ {skill}", *trials])


def read(log: str) -> EvalLog:
    if log == "latest":
        logs = list_eval_logs(str(Path("logs").resolve()))
        if not logs:
            sys.exit("there is no log in logs/")
        return read_eval_log(logs[0])
    return read_eval_log(log)


def check_of_graders(log: EvalLog) -> int:
    """For a log of check_graders: names every attempt that did not go as task.yaml says."""
    wrong = []
    for sample in log.samples or []:
        score = (sample.scores or {}).get("as_expected")
        if sample.error or score is None or score.value != 1:
            wrong.append(f"{sample.id}: {sample.error.message if sample.error else score.explanation if score else 'it has no score'}")
    print("\n\n".join(wrong + [f"{len(log.samples or []) - len(wrong)} of {len(log.samples or [])} attempts went as expected"]))
    return int(bool(wrong) or not log.samples or log.status != "success")


def main() -> int:
    parser = argparse.ArgumentParser(description="Show what a run of the evals says.")
    parser.add_argument("log", help="a file in logs/, or `latest`")
    parser.add_argument("--baseline", metavar="OLD", help="an earlier log to compare with")
    args = parser.parse_args()
    log = read(args.log)
    if log.eval.task == "check_graders":
        return check_of_graders(log)
    results = results_of(log)
    baseline = results_of(read(args.baseline)) if args.baseline else {}
    if log.status != "success":
        print(f"This run ended early ({log.status}), so trials are missing.\n")
    for suite in ("regression", "capability"):
        of_suite = {name: task for name, task in results.items() if task.suite == suite}
        if of_suite:
            print(f"{suite.upper()}: {totals(of_suite)}\n\n{table(of_suite, baseline)}\n")
    if skill := log.eval.task_args.get("manager_skill"):
        print(f"{who_read(Path(skill).name, results)}\n")
    if notes := what_to_look_at(results):
        print("LOOK AT\n" + "\n".join(f"- {note}" for note in notes))
    return int(any(task.suite == "regression" and not task.always_passed for task in results.values()))


if __name__ == "__main__":
    sys.exit(main())
