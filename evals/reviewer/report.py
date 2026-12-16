import argparse
import json
import sys
from pathlib import Path

from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log

BASELINE = Path(__file__).parent / "baseline.json"
# The label of each number, and whether a higher value is better.
NUMBERS = {
    "bugs_caught": ("Bugs caught", True),
    "false_alarms": ("Important findings per clean change", False),
    "asked_too_few": ("Asked too few people", False),
    "usd_per_review": ("Dollars per review, at API prices", False),
}


def numbers(log: EvalLog) -> dict[str, float]:
    metrics = log.results.scores[0].metrics
    return {key: metrics[key].value for key in NUMBERS if key in metrics}


def cases(log: EvalLog) -> list[str]:
    return sorted({str(sample.id) for sample in log.samples or []})


def change(key: str, now: float, then: float | None) -> str:
    if then is None:
        return ""
    if abs(now - then) < 0.005:
        return "same"
    return "better" if (now > then) == NUMBERS[key][1] else "**worse**"


def report(log: EvalLog, baseline: dict | None) -> str:
    if log.status != "success" or not log.results:
        return f"## Reviewer eval: {log.status}\n\n{log.error.message if log.error else 'No results.'}\n"
    now = numbers(log)
    if baseline is None:
        note, then = "No baseline yet. When a run is one to compare against, save it as the baseline (evals/README.md).", {}
    elif baseline["cases"] != cases(log):
        note, then = "Not compared with the baseline: this run had different cases.", {}
    else:
        note, then = f"Baseline: commit {baseline['commit']}, {baseline['date']}.", baseline["numbers"]
    rows = [
        f"| {NUMBERS[key][0]} | {value:.2f} | {then[key]:.2f} | {change(key, value, then[key])} |"
        if key in then
        else f"| {NUMBERS[key][0]} | {value:.2f} | | |"
        for key, value in now.items()
    ]
    samples = sorted(
        (sample.id, sample.epoch, next(iter(sample.scores.values())).explanation) for sample in log.samples or [] if sample.scores
    )
    lines = [f"- `{case}` run {epoch}: {explanation}" for case, epoch, explanation in samples]
    table = ["| Number | Now | Baseline | Change |", "| --- | --- | --- | --- |", *rows]
    return "\n".join(["## Reviewer eval", "", note, "", *table, "", *lines, ""])


def as_baseline(log: EvalLog) -> dict:
    commit = log.eval.revision.commit if log.eval.revision else "unknown"
    return {"commit": commit, "date": log.eval.created, "cases": cases(log), "numbers": numbers(log)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Show the latest reviewer eval's score next to the baseline.")
    parser.add_argument("logs", nargs="?", default="logs", help="Inspect's log folder")
    parser.add_argument("--save", nargs="?", const=BASELINE, type=Path, help=f"save this run as the baseline (default {BASELINE.name})")
    args = parser.parse_args()
    logs = list_eval_logs(args.logs)
    if not logs:
        sys.exit("No eval log found.")
    log = read_eval_log(logs[0])
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else None
    print(report(log, baseline))
    if args.save:
        if log.status != "success" or not log.results:
            sys.exit("Not saved: the run did not finish.")
        args.save.write_text(json.dumps(as_baseline(log), indent=1) + "\n")


if __name__ == "__main__":
    main()
