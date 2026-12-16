from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..github import read_history, read_issue, read_issues, read_pull_fields

LABEL = "incident"
FIELDS = {
    "Caused by": "caused_by",
    "Fixed by": "fixed_by",
    "What broke": "what_broke",
    "Which layer should have caught it": "layer",
}
NO_ANSWER = "_No response_"


@dataclass(frozen=True)
class Incident:
    repo: str
    number: int
    title: str
    url: str
    caused_by: int | None
    fixed_by: str
    what_broke: str
    layer: str


def form_fields(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for part in re.split(r"^### ", body or "", flags=re.M)[1:]:
        heading, _, answer = part.partition("\n")
        if (name := FIELDS.get(heading.strip())) and answer.strip() != NO_ANSWER:
            fields[name] = answer.strip()
    return fields


def pull_number(text: str) -> int | None:
    found = re.search(r"(?:#|/pull/|^)(\d+)\s*$", text.strip())
    return int(found.group(1)) if found else None


def incident(repo: str, issue: dict[str, Any]) -> Incident:
    fields = form_fields(issue["body"])
    return Incident(
        repo=repo,
        number=issue["number"],
        title=issue["title"],
        url=issue["html_url"],
        caused_by=pull_number(fields.get("caused_by", "")),
        fixed_by=fields.get("fixed_by", ""),
        what_broke=fields.get("what_broke", ""),
        layer=fields.get("layer", "Not sure"),
    )


def issue_address(text: str) -> tuple[str, int]:
    found = re.fullmatch(r"(?:https://github\.com/)?([\w.-]+/[\w.-]+)(?:/issues/|#)(\d+)/?", text.strip())
    if not found:
        raise ValueError(f"{text!r} is not an issue; give its URL, or owner/repo#number")
    return found.group(1), int(found.group(2))


async def read_incident(address: str) -> Incident:
    repo, number = issue_address(address)
    return incident(repo, await read_issue(repo, number))


async def read_incidents(repo: str) -> list[Incident]:
    return [incident(repo, issue) for issue in await read_issues(repo, LABEL)]


def caused_by(incidents: list[Incident], pulls: set[int]) -> list[Incident]:
    return [found for found in incidents if found.caused_by in pulls]


def layers(incidents: list[Incident]) -> Counter[str]:
    return Counter(found.layer for found in incidents)


def change_commits(pull: dict[str, Any], history: list[dict[str, Any]]) -> tuple[str, str]:
    landed = history[0]
    squashed = f"(#{pull['number']})" in landed["commit"]["message"].partition("\n")[0]
    if len(landed["parents"]) > 1 or squashed or pull["commits"] == 1:
        return landed["parents"][0]["sha"], landed["sha"]
    return history[pull["commits"]]["sha"], landed["sha"]


async def fixed_commit(repo: str, fixed_by: str) -> str | None:
    text = fixed_by.strip()
    if sha := re.search(r"(?:^|/commit/)([0-9a-f]{7,40})$", text):
        return sha.group(1)
    if (number := pull_number(text)) is not None:
        return (await read_pull_fields(repo, number))["merge_commit_sha"]
    return text or None


def case_id(found: Incident) -> str:
    words = re.sub(r"^incident:\s*", "", found.title, flags=re.I)
    slug = re.sub(r"[^a-z0-9]+", "-", words.lower()).strip("-")[:50].strip("-")
    return slug or f"incident-{found.number}"


async def eval_case(found: Incident) -> dict[str, Any]:
    if found.caused_by is None:
        raise ValueError(f"{found.url} does not say which pull request caused it (the Caused by field, like #42)")
    if not found.what_broke:
        raise ValueError(f"{found.url} does not say what broke")
    pull = await read_pull_fields(found.repo, found.caused_by)
    if not pull.get("merge_commit_sha") or not pull.get("merged_at"):
        raise ValueError(f"pull request #{found.caused_by} in {found.repo} was never merged")
    history = await read_history(found.repo, pull["merge_commit_sha"], pull["commits"] + 1)
    base, head = change_commits(pull, history)
    case = {"id": case_id(found), "repo": found.repo, "base": base, "head": head}
    if fixed := await fixed_commit(found.repo, found.fixed_by):
        case["fixed_by"] = fixed
    return {**case, "incident": found.url, "confirmed": False, "bug": found.what_broke}


async def case_from_issue(address: str) -> dict[str, Any]:
    return await eval_case(await read_incident(address))
