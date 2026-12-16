from __future__ import annotations

from dataclasses import dataclass

from ..asking import Asker, together
from .change import Change, describe
from .finders import CHANGE_QUESTIONS, find
from .findings import Finding, by_severity
from .fixed_findings import which_are_fixed
from .owners_rules import drop_against_review_rules
from .repeated_findings import drop_repeats
from .risk import Risk, judge_risk
from .voters import keep_worth_posting


@dataclass(frozen=True)
class Depth:
    passes: int
    voters: int
    effort: str
    budget_multiplier: float


DEPTHS = {"quick": Depth(1, 3, "medium", 1), "standard": Depth(1, 3, "high", 1), "deep": Depth(2, 5, "xhigh", 2.5)}


@dataclass(frozen=True)
class ChangeReview:
    findings: list[Finding]
    fixed: list[int]
    risk: Risk


async def review_change(asker: Asker, change: Change, depth: Depth, posted_before: list[str], open_findings: list[str]) -> ChangeReview:
    about = describe(change)
    for_findings, for_risk, for_fixed = asker.split_budget(0.7, 0.1, 0.1)
    found, risk, fixed = await together(
        find_and_vote(for_findings, about, CHANGE_QUESTIONS, depth, posted_before),
        judge_risk(for_risk, change),
        which_are_fixed(for_fixed, about, open_findings),
    )
    findings = await drop_against_review_rules(asker, change.review_rules, by_severity(found))
    return ChangeReview(findings, fixed, risk)


async def find_and_vote(asker: Asker, about: str, questions: list[str], depth: Depth, posted_before: list[str]) -> list[Finding]:
    (for_finding,) = asker.split_budget(0.6)
    reported = await find(for_finding, about, questions * depth.passes, depth.effort)
    distinct = await drop_repeats(asker, reported, posted_before)
    return await keep_worth_posting(asker, about, distinct, depth.voters, depth.effort)
