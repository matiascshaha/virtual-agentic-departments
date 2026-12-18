from __future__ import annotations

import asyncio
from pathlib import Path

from conftest import git, make_runtime
from test_flow import TIMEOUT

from vdept import github
from vdept.harness.base import Question
from vdept.messages.envelope import Envelope
from vdept.records.base import Agent, Task
from vdept.review.change_review.findings import Finding, Kind, Severity
from vdept.review.change_review.risk import Tier
from vdept.review.reviewed_repos import reviewed_repos
from vdept.runtime.review_requests import take_request
from vdept.runtime.reviewer import ReviewerRunner


def a_finding(**changes) -> Finding:
    given = dict(
        file="hello.txt", line=1, title="Typo", problem="It says helo.", evidence="hello.txt:1", fix="Write hello.", other_places=[]
    )
    return Finding(**{**given, "kind": Kind.BUG, "severity": Severity.IMPORTANT, **changes})


class Model:
    def __init__(self, tier: Tier = Tier.LOW, another_person: bool = False):
        self.tier, self.another_person = tier, another_person
        self.asked: list[tuple[str, str]] = []
        self.system_prompts: set[str] = set()
        self.error = ""
        self.finding = a_finding()

    def __call__(self, question: Question) -> dict:
        shape = question.answer_schema["title"]
        self.asked.append((shape, question.prompt))
        self.system_prompts.add(question.system_prompt)
        if self.error:
            raise RuntimeError(self.error)
        has_typo = "+helo" in question.prompt
        match shape:
            case "Findings":
                found = [self.finding] if has_typo and "does this change solve its problem" in question.prompt else []
                if "goes wrong in real use" in question.prompt:
                    found = [self.finding]
                return {"findings": [finding.model_dump() for finding in found]}
            case "Groups":
                posted = question.prompt.partition("<posted_before>")[2]
                return {"groups": [[0]], "already_posted": [0] if "It says helo." in posted else []}
            case "Ballot":
                return {"votes": [{"id": 0, "reason": "", "real": True, "severity": self.finding.severity, "kind": self.finding.kind}]}
            case "Verdicts":
                return {"verdicts": [{"id": 0, "evidence": "", "fixed": not has_typo}]}
            case "TierAnswer":
                return {"reason": "Small change.", "tier": self.tier}
            case "AnotherPerson":
                return {"reason": "Others will copy this.", "needs_a_person": self.another_person}
            case "RulesCheck":
                return {"reason": "", "against_the_rules": []}
        raise AssertionError(shape)

    def count(self, shape: str) -> int:
        return sum(asked == shape for asked, _ in self.asked)


def push(remotes: Path, branch: str, files: dict[str, str]) -> None:
    work = remotes.parent / "author"
    if not work.exists():
        git(remotes, "clone", "-q", str(remotes / "backend.git"), str(work))
    git(work, "checkout", "-q", "-B", branch)
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    git(work, "add", "-A")
    git(work, "-c", "user.name=a", "-c", "user.email=a@x", "commit", "-q", "--allow-empty", "-m", "change")
    git(work, "push", "-q", "origin", branch)


def reviewer(department: Path, model: Model) -> tuple[ReviewerRunner, object]:
    rt, harness = make_runtime(department, {})
    harness.answers = model
    return ReviewerRunner(rt, rt.reviewer), rt


async def look(runner: ReviewerRunner) -> None:
    for repo, name in reviewed_repos(runner.rt.project):
        for pull in await github.read_open_pulls(name):
            await runner.look_at(repo, pull)


async def head_of(number: int) -> str:
    return (await github.read_pull("acme/backend", number)).head


def add_commit(remotes: Path, branch: str, files: dict[str, str | bytes], start: str = "") -> None:
    work = remotes.parent / "author"
    if start:
        git(work, "checkout", "-q", "-B", branch, start)
    push(remotes, branch, files)


async def wait_for_file(path: Path) -> None:
    async with asyncio.timeout(TIMEOUT):
        while not await asyncio.to_thread(path.exists):  # noqa: ASYNC110
            await asyncio.sleep(0.005)


def messages_to_jobs(rt, monkeypatch) -> list[Envelope]:
    sent: list[Envelope] = []

    async def send(job: str, env: Envelope) -> None:
        sent.append(env)

    monkeypatch.setattr(rt, "send_to_agent", send)
    return sent


PLAN = "# Plan\n\n## Success criteria\n\n- [ ] run backend: test -f hello.txt\n- [x] review: the diff, by a worker\n"


MANAGER = "manager-1"


async def add_manager(rt) -> None:
    if await rt.records.get_agent(MANAGER) is None:
        await rt.records.create_request("x", Agent(id=MANAGER, request_id="r", role="manager", branch="typo"), Task(MANAGER, "x"))


async def ask_for_review(rt, number: int, take=take_request) -> None:
    payload = {"kind": "pull_request", "github_repo": "acme/backend", "number": number, "commit": await head_of(number)}
    given = dict(type="task.assigned", request_id="r", from_="manager", to="reviewer", reply_to=MANAGER)
    await add_manager(rt)
    await take(rt, "reviewer", Envelope(**given, payload=payload))
