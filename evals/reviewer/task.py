from __future__ import annotations

import dataclasses
import tempfile
from importlib import resources
from pathlib import Path

import yaml
from inspect_ai import Epochs, Task, task
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.scorer import Metric, SampleScore, Score, Target, metric, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from pydantic import BaseModel

from vdept.department.config import AgentSpec, Repo, load_agent
from vdept.git import clone
from vdept.harness.claude import ClaudeHarness
from vdept.review.asking import Asker, tagged
from vdept.review.change_review.change import RISK_FILE, Change, read_change
from vdept.review.change_review.findings import Finding, Severity, numbered
from vdept.review.change_review.logic import DEPTHS, review_change

HERE = Path(__file__).parent
REPO = HERE.parents[1]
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
    incident: str | None = None
    confirmed: bool


class Match(BaseModel):
    reason: str
    found: bool


@task
def reviewer(trials: int = 3, depth: str = "standard", max_usd: float = 15.0) -> Task:
    if depth not in DEPTHS:
        raise ValueError(f"depth must be one of {', '.join(DEPTHS)}")
    return Task(
        dataset=MemoryDataset(read_cases()),
        solver=review(depth, max_usd),
        scorer=judge(max_usd),
        epochs=Epochs(trials, "mean"),
    )


def read_cases() -> list[Sample]:
    cases = [Case(**yaml.safe_load(path.read_text())) for path in sorted((HERE / "cases").glob("*.yaml"))]
    return [Sample(id=case.id, input=case.bug or "A clean change: no known bug.", metadata=case.model_dump()) for case in cases]


def load_reviewer() -> AgentSpec:
    with resources.as_file(resources.files("vdept") / "templates" / "department" / "agents" / "reviewer") as folder:
        return load_agent(folder)


def with_todays_rules(change: Change) -> Change:
    today = {field: (REPO / name).read_text() for field, name in OWNERS_FILES.items() if not getattr(change, field)}
    return dataclasses.replace(change, **today)


@solver
def review(depth: str, max_usd: float) -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        case, agent = Case(**state.metadata), load_reviewer()
        with tempfile.TemporaryDirectory() as place:
            folder = Path(place) / "repo"
            git = await clone(Repo(name="repo", url=f"github.com/{case.repo}"), folder, agent.name)
            title, _, text = (await git("log", "-1", "--format=%B", case.head)).output.partition("\n")
            change = with_todays_rules(await read_change(git, case.base, case.head, title, text.strip()))
            await git("checkout", "-q", "--detach", case.head)
            asker = Asker(ClaudeHarness(None), agent, folder, max_usd * DEPTHS[depth].budget_multiplier)
            found = await review_change(asker, change, DEPTHS[depth], [], [])
        state.store.set("findings", [finding.model_dump() for finding in found.findings])
        state.store.set("people", found.risk.people)
        state.store.set("spent_usd", asker.spent_usd)
        state.output.completion = numbered(found.findings) or "No findings."
        return state

    return solve


def average(scores: list[SampleScore], key: str, bugs: bool | None = None) -> float:
    values = [s.score.value for s in scores if bugs is None or bool(s.score.value["is_bug"]) == bugs]
    return sum(value[key] for value in values) / max(len(values), 1)


@metric
def bugs_caught() -> Metric:
    def compute(scores: list[SampleScore]) -> float:
        return average(scores, "caught", bugs=True)

    return compute


@metric
def false_alarms() -> Metric:
    def compute(scores: list[SampleScore]) -> float:
        return average(scores, "important", bugs=False)

    return compute


@metric
def asked_too_few() -> Metric:
    def compute(scores: list[SampleScore]) -> float:
        return average(scores, "asked_too_few")

    return compute


@metric
def usd_per_review() -> Metric:
    def compute(scores: list[SampleScore]) -> float:
        return average(scores, "spent_usd")

    return compute


@scorer(metrics=[bugs_caught(), false_alarms(), asked_too_few(), usd_per_review()])
def judge(max_usd: float):
    async def score(state: TaskState, target: Target) -> Score:
        case = Case(**state.metadata)
        findings = [Finding(**finding) for finding in state.store.get("findings")]
        people, spent = state.store.get("people"), state.store.get("spent_usd")
        caught = False
        if case.bug and findings:
            with tempfile.TemporaryDirectory() as empty:
                asker = Asker(ClaudeHarness(None), load_reviewer(), Path(empty), max_usd)
                caught = await was_caught(asker, case.bug, findings)
                spent += asker.spent_usd
        important = sum(finding.severity == Severity.IMPORTANT for finding in findings)
        value = {
            "is_bug": float(case.bug is not None),
            "caught": float(caught),
            "important": float(important),
            "asked_too_few": float(case.people is not None and people < case.people),
            "spent_usd": spent,
        }
        verdict = ("caught" if caught else "MISSED") if case.bug else "clean"
        return Score(value=value, explanation=f"{verdict}: {important} Important, {len(findings)} in all, {people} people")

    return score


async def was_caught(asker: Asker, bug: str, findings: list[Finding]) -> bool:
    question = (
        f"{tagged('known_bug', bug)}\n\n{tagged('reported_findings', numbered(findings))}\n\n"
        "Does one of the findings describe the known bug, so that an author who fixed the finding would have fixed the "
        "bug? A finding about the same code but a different problem does not count."
    )
    return (await asker.ask(question, Match, effort="low")).found
