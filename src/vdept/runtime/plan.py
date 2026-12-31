"""The manager's plan file (R12): the tracker and the team page (R23).

One plan per scope, at context/<the manager's branch>/plan.md, for example context/req-42/main/plan.md, written only by its manager.
The success criteria are a checklist (R33). Each item is either a command that must pass
or a review that someone must approve:

    ## Success criteria
    - [ ] run backend: pytest -q
    - [ ] run: npm test
    - [x] review: reviewer approves the payments API

A ``run`` item names the repo to run in (``run backend:``) or runs in the first repo in project.yaml. In an organization it has to name one.
A ``review`` item counts as met only once the manager has ticked it.

The conventions that several pieces of work share are in the plan too (R38), so it is pushed as soon as it is saved: a worker reads it
when it starts, and the code review reads the newest one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..git import Git
from ..harness.base import ToolError
from ..records.base import Agent
from .shared import Runtime, Turn

REQUIREMENTS = "requirements.md"  # in the context repo: how the project's software should behave (R60)
DECISIONS = "design-decisions.md"  # next to it: the design choices that affect more than one piece of work or are hard to undo (R66)
_CRITERIA_HEADING = re.compile(r"^#{2,3}\s+success criteria\s*$", re.IGNORECASE)
_HEADING = re.compile(r"^#{1,6}\s+")
_ITEM = re.compile(r"^\s*[-*]\s+\[(?P<mark>[ xX])\]\s+(?P<body>.+?)\s*$")
_RUN = re.compile(r"^run(?:\s+(?P<repo>[A-Za-z0-9_.-]+))?\s*:\s*(?P<cmd>.+)$", re.IGNORECASE)
_REVIEW = re.compile(r"^review\s*:\s*(?P<what>.+)$", re.IGNORECASE)


@dataclass
class Criterion:
    kind: str  # "run" or "review"
    text: str
    checked: bool
    repo: str | None = None
    command: str | None = None


def plan_path(context_dir: Path, branch: str) -> Path:
    return context_dir / branch / "plan.md"


def plan_file(turn: Turn) -> Path:
    if turn.context is None:
        raise ToolError("this project has no context_repo in project.yaml, so there is nowhere to keep the plan")
    return plan_path(turn.context.path, turn.me.branch)


@dataclass
class Pushed:
    problem: str = ""  # why it could not be pushed
    overtaken: bool = False  # another request changed the requirements or the design decisions at the same time
    told: list[str] = field(default_factory=list)  # the workers that were sent what changed for them (tools.share_context)


async def push_context(rt: Runtime, context: Git, message: str) -> Pushed:
    """Commit the context repo and push what its main branch lacks.

    Only the project's requirements and design decisions have several writers. Where two change the same lines, the first to push wins, and the other is
    told, so nothing disappears unseen and the plan still gets through.
    """
    main = rt.repo(rt.project.context_repo).branch
    await context.commit_all(message)
    ahead = await context("rev-list", "--count", f"origin/{main}..HEAD", check=False)
    if ahead.ok and ahead.output.strip() == "0":
        return Pushed()
    mine = await _shared(context)
    pushed = await context.push(main)
    if not pushed.ok:
        # In a rebase, "ours" is what is already on main.
        if not (await context("pull", "-q", "--rebase", "-X", "ours", "origin", main, check=False)).ok:
            await context("rebase", "--abort", check=False)
        pushed = await context.push(main)
    if not pushed.ok:
        return Pushed(pushed.output.strip()[-300:])
    return Pushed(overtaken=await _shared(context) != mine)


async def _shared(context: Git) -> list[str | None]:
    return [await context.file_at("HEAD", name) for name in (REQUIREMENTS, DECISIONS)]


async def newest_plan(turn: Turn) -> str:
    """The manager's plan as it is now: it can change while a worker is at work."""
    if turn.context is None:
        return ""
    main, path = turn.rt.repo(turn.rt.project.context_repo).branch, plan_path(turn.context.path, turn.plan_branch)
    await turn.context("fetch", "-q", "origin", main, check=False)
    pushed = await turn.context.file_at(f"origin/{main}", path.relative_to(turn.context.path).as_posix())
    return pushed or (path.read_text() if path.is_file() else "")


def section(markdown: str, title: str) -> str:
    """What a plan has under one of its `##` headings, without the heading."""
    found = re.search(rf"^##\s+{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", markdown, re.IGNORECASE | re.MULTILINE | re.DOTALL)
    return found[1].strip() if found else ""


def parse_criteria(markdown: str) -> list[Criterion]:
    criteria: list[Criterion] = []
    in_section = False
    for line in markdown.splitlines():
        if _CRITERIA_HEADING.match(line.strip()):
            in_section = True
            continue
        if in_section and _HEADING.match(line):
            break
        if not in_section:
            continue
        m = _ITEM.match(line)
        if not m:
            continue
        body, checked = m["body"], m["mark"] != " "
        if run := _RUN.match(body):
            criteria.append(Criterion("run", body, checked, repo=run["repo"], command=run["cmd"].strip().strip("`")))
        elif review := _REVIEW.match(body):
            criteria.append(Criterion("review", review["what"], checked))
        else:
            criteria.append(Criterion("review", body, checked))
    return criteria


def skeleton(manager: Agent, spec: str) -> str:
    return (
        f"# Plan: {manager.branch}\n\n"
        f"Manager: {manager.id}\n"
        f"Parent: {manager.manager_id or 'person (channel)'}\n\n"
        f"## Ask\n\n{spec.strip()}\n\n"
        "## Conventions\n\n(none yet)\n\n"
        "## Test cases\n\n(none yet)\n\n"
        "## Team\n\n(none yet)\n\n"
        "## Steps\n\n| # | Step | Owner | Status | Depends on |\n| --- | --- | --- | --- | --- |\n\n"
        "## Success criteria\n\n"
    )
