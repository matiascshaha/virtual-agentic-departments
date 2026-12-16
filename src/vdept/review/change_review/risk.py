from __future__ import annotations

import re
from enum import StrEnum
from fnmatch import fnmatch

from pydantic import BaseModel

from ..asking import Asker, prompt, tagged
from .change import RISK_FILE, Change, what_changed

CI_WORKFLOWS = [".github/workflows/*", ".github/actions/*"]
REVIEW_SETTINGS = [RISK_FILE, "REVIEW.md", "*/REVIEW.md", "CLAUDE.md", "*/CLAUDE.md"]
ONE_PERSON = "always needs a person"
TWO_PEOPLE = "always needs two people"
DEFAULT_TIERS = """\
- Low: docs, copy, internal-only features, additive changes behind a flag.
- Medium: ordinary product changes, and changes to sensitive areas such as caching, the updater or system prompts.
- High: the highest-risk code, such as billing, sign-in and permissions, releases, and deleting or migrating data."""


class Tier(StrEnum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"


PEOPLE = {Tier.LOW: 0, Tier.MEDIUM: 1, Tier.HIGH: 2}


class TierAnswer(BaseModel):
    reason: str
    tier: Tier


class AnotherPerson(BaseModel):
    reason: str
    needs_a_person: bool


class Risk(BaseModel):
    tier: Tier
    people: int
    reason: str


async def judge_risk(asker: Asker, change: Change) -> Risk:
    about = "\n\n".join(
        [
            what_changed(change),
            tagged("risk_tiers", change.risk_rules or DEFAULT_TIERS),
        ]
    )
    picked = await asker.ask(f"{about}\n\n{prompt('risk_tier')}", TierAnswer, effort="medium")
    risk = Risk(tier=picked.tier, people=PEOPLE[picked.tier], reason=picked.reason)
    for_path = people_for_paths(change)
    if for_path and for_path.people > risk.people:
        return risk.model_copy(update={"people": for_path.people, "reason": f"{picked.reason} {for_path.reason}"})
    if risk.people == 0:
        second = await asker.ask(f"{about}\n\n{prompt('another_person')}", AnotherPerson, effort="medium")
        if second.needs_a_person:
            return risk.model_copy(update={"people": 1, "reason": f"{picked.reason} A person is needed anyway: {second.reason}"})
    return risk


class PathRule(BaseModel):
    people: int
    reason: str


def people_for_paths(change: Change) -> PathRule | None:
    rules = [(2, TWO_PEOPLE, listed_paths(change.risk_rules, TWO_PEOPLE))]
    rules.append((1, ONE_PERSON, CI_WORKFLOWS + REVIEW_SETTINGS + listed_paths(change.risk_rules, ONE_PERSON)))
    for people, wording, patterns in rules:
        for file in change.files:
            if any(fnmatch(file, pattern) for pattern in patterns):
                return PathRule(people=people, reason=f"`{file}` {wording}.")
    return None


def listed_paths(risk_rules: str, heading: str) -> list[str]:
    paths, inside = [], False
    for line in risk_rules.splitlines():
        if line.startswith("#"):
            inside = line.strip("# ").lower() == heading
        elif inside and (item := re.match(r"^\s*[-*]\s+`?([^`\s]+)`?", line)):
            paths.append(item[1])
    return paths
