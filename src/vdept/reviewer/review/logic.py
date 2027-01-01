"""The review itself: what is wrong with a change, how risky it is, and which earlier findings it fixed.

It needs a checkout of the code and Claude. It knows nothing about GitHub, so anything can start it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .asking import Asker, together
from .change import Change, describe
from .finders import QUESTIONS, find
from .findings import Finding, Severity, by_severity, files_behind
from .fixed_findings import which_are_fixed
from .owners_rules import drop_against_review_rules
from .repeated_findings import drop_repeats
from .risk import Risk, judge_risk
from .voters import keep_worth_posting

MOST_NITS = 3  # in one review
VOTERS = 3


@dataclass(frozen=True)
class ChangeReview:
    findings: list[Finding]  # the worst first
    nits_left_out: int
    fixed: list[int]  # which of the open findings are fixed now, by their place in the list
    risk: Risk


async def review_change(asker: Asker, change: Change, posted_before: list[str], open_findings: list[str]) -> ChangeReview:
    without_any_diff = replace(change, new_since_last_review=None)
    for_findings, for_risk, for_fixed = asker.split_budget(0.7, 0.1, 0.1)
    found, risk, fixed = await together(
        _find_and_vote(for_findings, change, posted_before),
        judge_risk(for_risk, change),
        which_are_fixed(for_fixed, describe(without_any_diff, about=[]), open_findings),
    )
    allowed = await drop_against_review_rules(asker, change.review_rules, by_severity(found))
    findings = _without_extra_nits(allowed)
    return ChangeReview(findings, len(allowed) - len(findings), fixed, risk)


def _without_extra_nits(findings: list[Finding]) -> list[Finding]:
    """An agent fixes every nit, and each fix is another commit and another round."""
    extra = [finding for finding in findings if finding.severity == Severity.NIT][MOST_NITS:]
    return [finding for finding in findings if finding not in extra]


async def _find_and_vote(asker: Asker, change: Change, posted_before: list[str]) -> list[Finding]:
    (for_finding,) = asker.split_budget(0.6)
    reported = await find(for_finding, describe(change), QUESTIONS)
    distinct = await drop_repeats(asker, reported, posted_before)
    return await keep_worth_posting(asker, describe(change, about=files_behind(distinct, change.files)), distinct, VOTERS)
