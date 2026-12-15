from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import tempfile
from datetime import datetime
from importlib import resources
from pathlib import Path

import yaml
from pydantic import BaseModel

from vdept.department.config import AgentSpec, Repo, load_agent
from vdept.git import GitError, clone, run
from vdept.harness.claude import ClaudeHarness
from vdept.review.asking import Asker, ReviewFailed, tagged
from vdept.review.change_review.change import RISK_FILE, Change, read_change
from vdept.review.change_review.findings import Finding, Severity, numbered
from vdept.review.change_review.logic import DEPTHS, review_change

HERE = Path(__file__).parent
REPO = HERE.parents[1]
KEPT = HERE / "kept.json"
# Not REVIEW.md: some of its checks were written after these bugs, so it would give the answers away.
OWNERS_FILES = {"project_rules": "CLAUDE.md", "risk_rules": RISK_FILE}


class Case(BaseModel):
    id: str
    repo: str
    base: str
    head: str
    bug: str | None
    people: int | None = None
    fixed_by: str | None = None
    confirmed: bool


class Match(BaseModel):
    reason: str
    found: bool


class Result(BaseModel):
    case: str
    caught: bool | None
    important: int
    people: int
    asked_too_few: bool
    spent_usd: float
    findings: list[Finding]


class Score(BaseModel):
    caught: float
    false_alarms: float
    asked_too_few: float

    def beats(self, other: Score) -> bool:
        mine, theirs = (self.caught, -self.false_alarms, -self.asked_too_few), (other.caught, -other.false_alarms, -other.asked_too_few)
        return mine != theirs and all(one >= two for one, two in zip(mine, theirs, strict=True))


class Run(BaseModel):
    commit: str
    model: str
    depth: str
    failed: list[str]
    results: list[Result]


def with_todays_rules(change: Change) -> Change:
    today = {field: (REPO / name).read_text() for field, name in OWNERS_FILES.items() if not getattr(change, field)}
    return dataclasses.replace(change, **today)


def load_reviewer() -> AgentSpec:
    with resources.as_file(resources.files("vdept") / "templates" / "department" / "agents" / "reviewer") as folder:
        return load_agent(folder)


async def run_case(case: Case, depth: str, max_usd: float) -> Result:
    agent = load_reviewer()
    with tempfile.TemporaryDirectory() as place:
        folder = Path(place) / "repo"
        git = await clone(Repo(name="repo", url=f"github.com/{case.repo}"), folder, agent.name)
        title, _, text = (await git("log", "-1", "--format=%B", case.head)).output.partition("\n")
        change = with_todays_rules(await read_change(git, case.base, case.head, title, text.strip()))
        await git("checkout", "-q", "--detach", case.head)
        asker = Asker(ClaudeHarness(None), agent, folder, max_usd * DEPTHS[depth].budget_multiplier)
        review = await review_change(asker, change, DEPTHS[depth], [], [])
        findings, people = review.findings, review.risk.people
        caught = await was_caught(asker, case.bug, findings) if case.bug else None
    important = sum(finding.severity == Severity.IMPORTANT for finding in findings)
    too_few = case.people is not None and people < case.people
    return Result(
        case=case.id, caught=caught, important=important, people=people, asked_too_few=too_few, spent_usd=asker.spent_usd, findings=findings
    )


async def was_caught(asker: Asker, bug: str, findings: list[Finding]) -> bool:
    if not findings:
        return False
    question = (
        f"{tagged('known_bug', bug)}\n\n{tagged('reported_findings', numbered(findings))}\n\n"
        "Does one of the findings describe the known bug, so that an author who fixed the finding would have fixed the "
        "bug? A finding about the same code but a different problem does not count."
    )
    return (await asker.ask(question, Match, effort="low")).found


def read_cases(wanted: list[str]) -> list[Case]:
    cases = [Case(**yaml.safe_load(path.read_text())) for path in sorted((HERE / "cases").glob("*.yaml"))]
    if unknown := set(wanted) - {case.id for case in cases}:
        sys.exit(f"No such case: {', '.join(sorted(unknown))}")
    return [case for case in cases if not wanted or case.id in wanted]


def score(results: list[Result]) -> Score:
    bugs = [result.caught for result in results if result.caught is not None]
    clean = [result.important for result in results if result.caught is None]
    too_few = sum(result.asked_too_few for result in results) / max(len(results), 1)
    return Score(asked_too_few=too_few, caught=sum(bugs) / max(len(bugs), 1), false_alarms=sum(clean) / max(len(clean), 1))


def line(result: Result) -> str:
    verdict = {True: "caught", False: "MISSED", None: "clean"}[result.caught]
    return f"{result.case:32} {verdict:8} {result.important} Important, {len(result.findings)} in all, {result.people} people{' (TOO FEW)' if result.asked_too_few else ''}  ${result.spent_usd:.2f}"


async def run_all(cases: list[Case], depth: str, max_usd: float, saved: Path) -> Run:
    commit = (await run(["git", "describe", "--always", "--dirty"], REPO)).output.strip()
    done = Run(commit=commit, model=load_reviewer().header.model, depth=depth, failed=[], results=[])
    saved.parent.mkdir(exist_ok=True)
    for case in cases:
        try:
            done.results.append(await run_case(case, depth, max_usd))
            print(line(done.results[-1]), flush=True)
        except (ReviewFailed, GitError) as e:
            done.failed.append(case.id)
            print(f"{case.id:32} did not finish: {e}", flush=True)
        saved.write_text(done.model_dump_json(indent=1))
    return done


def keep(now: Score) -> None:
    if KEPT.exists() and not now.beats(Score.model_validate_json(KEPT.read_text())):
        sys.exit(f"Not kept: it does not beat {KEPT.read_text().strip()}")
    KEPT.write_text(now.model_dump_json(indent=1) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Score the reviewer (R40) on past changes, some with a known bug and some clean.")
    parser.add_argument("cases", nargs="*", help="case ids; default: all")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--depth", choices=DEPTHS, default="standard")
    parser.add_argument("--max-usd", type=float, default=15.0, help="limit for each case and trial")
    parser.add_argument("--keep", action="store_true", help="save this score, if it is better, as the one to beat")
    args = parser.parse_args()
    if args.keep and args.cases:
        parser.error("--keep needs every case, so do not name any")
    saved = HERE / "results" / f"{datetime.now():%Y-%m-%d-%H%M%S}.json"
    done = asyncio.run(run_all(read_cases(args.cases) * args.trials, args.depth, args.max_usd, saved))
    now = score(done.results)
    unconfirmed = sum(not case.confirmed for case in read_cases(args.cases))
    print(
        f"\nBugs caught: {now.caught:.0%}. Important findings per clean change: {now.false_alarms:.1f}. "
        f"Asked too few people: {now.asked_too_few:.0%}. Details: {saved}\n"
        f"{unconfirmed} of these cases have not been confirmed by someone who knows the code."
    )
    if done.failed:
        sys.exit(f"{len(done.failed)} did not finish, so this score is not complete.")
    if args.keep:
        keep(now)


if __name__ == "__main__":
    main()
