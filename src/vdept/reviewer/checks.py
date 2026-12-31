"""The reviewer's own checks on a commit. GitHub lets only the App that made a check change it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .client import GitHub

LONGEST_TEXT = 65_000  # GitHub's limit is 65,535 characters

State = Literal["pending", "success", "failure"]


@dataclass(frozen=True)
class Check:
    state: State
    title: str
    text: str = ""  # shown under the title, on the check's own page
    id: int = 0


async def read_checks(github: GitHub, repo: str, commit: str, app_id: int) -> dict[str, Check]:
    """The newest of each name, only those of this App."""
    found = await github.every_page(f"repos/{repo}/commits/{commit}/check-runs?app_id={app_id}&filter=latest&per_page=100", "check_runs")
    ours = sorted((run for run in found if run["app"]["id"] == app_id), key=lambda run: run["id"])
    return {run["name"]: _check(run) for run in ours}


async def show_check(github: GitHub, repo: str, commit: str, name: str, wanted: Check, shown: Check | None) -> Check:
    ended = {} if wanted.state == "pending" else {"conclusion": wanted.state}
    output = {"title": wanted.title, "summary": wanted.title, "text": wanted.text}
    body = {"name": name, "status": "completed" if ended else "in_progress", **ended, "output": output}
    if shown and (shown.state == "pending" or ended):
        run = await github.patch(f"repos/{repo}/check-runs/{shown.id}", body)
    else:  # one that has ended does not start again; a new one takes its place
        run = await github.post(f"repos/{repo}/check-runs", {**body, "head_sha": commit})
    return Check(wanted.state, wanted.title, wanted.text, run["id"])


def _check(run: dict) -> Check:
    state: State = "pending" if run["status"] != "completed" else "success" if run["conclusion"] == "success" else "failure"
    return Check(state, run["output"]["title"] or "", run["output"]["text"] or "", run["id"])
