import sys

from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log

NUMBERS = {
    "bugs_caught": "Bugs caught",
    "false_alarms": "Important findings per clean change",
    "asked_too_few": "Asked too few people",
    "usd_per_review": "Dollars per review, at API prices",
}


def report(log: EvalLog) -> str:
    if log.status != "success" or not log.results:
        return f"## Reviewer eval: {log.status}\n\n{log.error.message if log.error else 'No results.'}\n"
    metrics = log.results.scores[0].metrics
    rows = [f"| {label} | {metrics[key].value:.2f} |" for key, label in NUMBERS.items() if key in metrics]
    samples = sorted(
        (sample.id, sample.epoch, next(iter(sample.scores.values())).explanation) for sample in log.samples or [] if sample.scores
    )
    lines = [f"- `{case}` run {epoch}: {explanation}" for case, epoch, explanation in samples]
    return "\n".join(["## Reviewer eval", "", "| Number | Value |", "| --- | --- |", *rows, "", *lines, ""])


def main() -> None:
    logs = list_eval_logs(sys.argv[1] if len(sys.argv) > 1 else "logs")
    if not logs:
        sys.exit("No eval log found.")
    print(report(read_eval_log(logs[0])))


if __name__ == "__main__":
    main()
