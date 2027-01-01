"""`vd review`: one review, printed and not posted, to see what the reviewer would say."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import aiohttp

from ..department.config import AgentHeader, AgentSpec
from ..department.validate import validate
from ..git import Git
from ..harness.base import Harness
from .client import GitHub
from .comments import summary
from .pulls import PULL_URL, read_pull
from .review.asking import Asker, ReviewFailed
from .review.change import Change, read_change
from .review.logic import review_change
from .reviewing import check_out, clone, login_with

DEFAULT = AgentSpec(
    header=AgentHeader(name="reviewer", purpose="", accepts="", kind="reviewer", max_budget_usd=15.0), prompt="", version=""
)


def reviewer_of(department: Path) -> AgentSpec:
    """The department's own reviewer, or one with the usual settings when there is no department or it has none."""
    if not (department / "project.yaml").exists():
        return DEFAULT
    found, issues = validate(department)
    if found is None:
        raise ReviewFailed("\n".join(["The department has errors, so its reviewer cannot be used:", *map(str, issues)]))
    return next((agent for agent in found.agents.values() if agent.is_reviewer), DEFAULT)


async def try_review(what: str, base: str, agent: AgentSpec, max_usd: float | None, harness: Harness, show: Callable[[str], None]) -> None:
    with tempfile.TemporaryDirectory(prefix="vd-review-") as place:
        folder = Path(place) / "repo"
        change, head = await (_of_pull(what, folder) if PULL_URL.match(what) else _of_folder(Path(what), folder, base))
        asker = Asker(harness.ask, folder, agent, max_usd)
        review = await review_change(asker, change, [], [])
    show(summary(review, 0, 1, head, asker.spent_usd))
    for finding in review.findings:
        show(f"\n---\n\n{finding.severity}: {finding.title}\n{finding.file}:{finding.line}\n\n{finding.problem}")
        show(f"\nFix: {finding.fix}\n\nEvidence: {finding.evidence}")


async def _of_pull(address: str, folder: Path) -> tuple[Change, str]:
    repo, number = PULL_URL.match(address).groups()
    token = os.environ.get("GH_TOKEN", "")

    async def given() -> str:
        return token

    async with aiohttp.ClientSession(trust_env=True) as session:
        pull = await read_pull(GitHub(session, given if token else None), repo, int(number))
    git = await clone(pull.clone_url, folder, login_with(token) if token else None)
    # Where its base was then: a merged change is on the base branch by now, so against that it would be empty.
    return await check_out(git, pull, pull.base), pull.head


async def _of_folder(repo: Path, folder: Path, base: str) -> tuple[Change, str]:
    """On a copy, so nothing the person has open is touched. Only what is committed counts."""
    own = Git(repo.resolve(), "reviewer")
    head, start = [await own.commit_at(f"{name}^{{commit}}") for name in ("HEAD", base)]
    title, _, text = (await own("log", "-1", "--format=%B", head)).output.partition("\n")
    git = await clone(str(repo.resolve()), folder)
    change = await read_change(git, start, head, title, text.strip())
    await git("checkout", "-q", "--detach", head)
    return change, head
