"""The manager's plan file (R12): the tracker and the team page (R23).

One plan per scope, at context/<request>/<scope>/plan.md, written only by its manager.
The success criteria are a checklist (R33). Each item is either a command that must pass
or a review that someone must approve:

    ## Success criteria
    - [ ] run backend: pytest -q
    - [ ] run: npm test
    - [x] review: reviewer approves the payments API

A ``run`` item names the repo to run in (``run backend:``) or runs in the first repo.
A ``review`` item counts as met only once the manager has ticked it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..harness.base import ToolError
from ..messages.naming import JobKey, token
from .shared import Turn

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


def plan_path(context_dir: Path, job: JobKey) -> Path:
    return context_dir / token(job.request_id) / token(job.scope) / "plan.md"


def plan_file(turn: Turn) -> Path:
    if turn.context is None:
        raise ToolError("this project has no context_repo in project.yaml, so there is nowhere to keep the plan")
    return plan_path(turn.context.path, turn.job)


def branch_name(job: JobKey) -> str:
    """The team branch for an assignment, for example req-42/payments."""
    return f"{token(job.request_id)}/{token(job.scope)}"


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


def skeleton(job: JobKey, parent: str | None, spec: str) -> str:
    return (
        f"# Plan: {job.request_id} / {job.scope}\n\n"
        f"Branch: {branch_name(job)}\n"
        f"Parent: {parent or 'person (channel)'}\n\n"
        f"## Ask\n\n{spec.strip()}\n\n"
        "## Team\n\n(none yet)\n\n"
        "## Steps\n\n| # | Step | Owner | Status | Depends on |\n| --- | --- | --- | --- | --- |\n\n"
        "## Success criteria\n\n"
    )
