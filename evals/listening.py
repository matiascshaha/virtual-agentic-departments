"""Does VD see which messages of a channel are for it, and where they belong (R79)? Asks the real model about listening_cases.yaml.

uv run python evals/listening.py                      # once, with the model that VD uses
uv run python evals/listening.py --times 3 --model haiku --effort low
"""

from __future__ import annotations

import argparse
import asyncio
import re
import tempfile
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

import yaml

from vdept.department.config import MODELS
from vdept.harness.claude import ClaudeHarness
from vdept.runtime.listening import EFFORT, MODEL, Decisions, Page, Said, Thread, about_message, question

CASES = Path(__file__).with_name("listening_cases.yaml")
STATES = {"working": "VD is working on it", "waits": "waits for a person", "finished": "finished", "stopped": "a person stopped it"}
AT_ONCE = 8


def load() -> list[dict]:
    return yaml.safe_load(CASES.read_text())["cases"]


def page(case: dict) -> Page:
    threads = [Thread(t["title"], STATES[t["state"]], t.get("asks", ""), t.get("last", "")) for t in case["threads"]]
    lines = [(line, False) for line in case.get("before", [])] + [(line, True) for line in case["new"]]
    said = []
    for number, (line, is_new) in enumerate(lines):
        who, text = line.split(": ", 1)
        name, _, thread = who.partition("#")
        said.append(Said(name, text, len(lines) - number, int(thread) if thread else None, is_new))
    under = about_message(case["under"]["text"], case["under"].get("thread")) if "under" in case else ""
    return Page(threads, said, under, len({one.who for one in said} - {"VD"}))


def is_right(got: str, want: str) -> bool:
    """A stop without a number is right for any, because VD asks then. So is a right action whose numbers nobody asked for."""
    return any(got == one or (one in ("unsure", "nothing", "start", "stop") and got.split()[0] == one) for one in want.split(" | "))


async def ask(harness: ClaudeHarness, case: dict, model: str, effort: str | None) -> tuple[list[str], list[str], float]:
    with tempfile.TemporaryDirectory() as folder:
        answer = await harness.ask(replace(question(page(case).text(), Path(folder)), model=model, effort=effort))
    if answer.error:
        return [f"error: {answer.error}"] * len(case["new"]), [""] * len(case["new"]), answer.cost_usd or 0.0
    by_message = {d.message: d for d in Decisions.model_validate(answer.value).decisions}
    found = [by_message.get(n) for n in range(1, len(case["new"]) + 1)]
    got = ["missing" if d is None else " ".join([d.do, *map(str, d.numbers)]) for d in found]
    return got, [d.why if d else "" for d in found], answer.cost_usd or 0.0


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=MODEL, help="opus, sonnet, haiku or a full id")
    parser.add_argument("--effort", default=EFFORT, help='low, medium, high, or "none" for a model without it')
    parser.add_argument("--times", type=int, default=1)
    parser.add_argument("--only", default="", help="a pattern for the ids")
    options = parser.parse_args()
    model, effort = MODELS.get(options.model, options.model), None if options.effort == "none" else options.effort
    cases = [case for case in load() if re.search(options.only, case["id"])] * options.times
    harness, slots, seconds = ClaudeHarness(), asyncio.Semaphore(AT_ONCE), []

    async def one(case: dict):
        async with slots:
            began = time.monotonic()
            found = await ask(harness, case, model, effort)
            seconds.append(time.monotonic() - began)
            return found

    answers = await asyncio.gather(*(one(case) for case in cases))
    wrong, total, kinds = Counter(), 0, Counter()
    for case, (got, why, _) in zip(cases, answers, strict=True):
        for number, want in enumerate(case["want"]):
            total += 1
            if not is_right(got[number], want):
                wrong[case["id"]] += 1
                kinds[f"{want.split()[0]} -> {got[number].split()[0]}"] += 1
                print(f"WRONG {case['id']}: {case['new'][number]!r}\n   want {want}, got {got[number]} ({why[number]})")
    right = total - sum(wrong.values())
    print(f"\n{model}, effort {effort}: {right} of {total} right ({right / total:.0%})")
    print(f"kinds of mistakes: {dict(kinds)}\nby case: {dict(wrong)}")
    print(f"cost: ${sum(cost for *_, cost in answers):.2f}, ${sum(cost for *_, cost in answers) / len(answers):.4f} a question")
    print(f"time: {sorted(seconds)[len(seconds) // 2]:.1f} s in the middle, {max(seconds):.1f} s at most")


if __name__ == "__main__":
    asyncio.run(main())
