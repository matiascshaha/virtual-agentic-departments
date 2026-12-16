from __future__ import annotations

from collections import Counter

from pydantic import BaseModel

from ..asking import Asker, prompt, tagged, together
from .findings import WORST_FIRST, Finding, Kind, Severity, numbered

NOT_WORTH_POSTING = {Kind.STYLE, Kind.DIAGNOSTIC, Kind.CLEANUP}


class Vote(BaseModel):
    id: int
    reason: str
    real: bool
    severity: Severity
    kind: Kind


class Ballot(BaseModel):
    votes: list[Vote]


async def keep_worth_posting(asker: Asker, about: str, findings: list[Finding], voters: int, effort: str) -> list[Finding]:
    if not findings:
        return []
    question = "\n\n".join([about, tagged("reported_findings", numbered(findings)), prompt("vote"), prompt("severities")])
    parts = asker.split_budget(*[1 / voters] * voters)
    ballots = await together(*(part.ask(question, Ballot, effort) for part in parts))
    return apply_votes(findings, ballots)


def apply_votes(findings: list[Finding], ballots: list[Ballot]) -> list[Finding]:
    confirmed = []
    for i, finding in enumerate(findings):
        cast = [{vote.id: vote for vote in ballot.votes}.get(i) for ballot in ballots]
        agreeing = [vote for vote in cast if vote and vote.real]
        if len(agreeing) * 2 <= len(ballots):
            continue
        if sum(vote.kind in NOT_WORTH_POSTING for vote in agreeing) * 2 >= len(agreeing):
            continue
        kinds = [vote.kind for vote in agreeing]
        kind = Kind.SECURITY if Kind.SECURITY in kinds else Counter(kinds).most_common(1)[0][0]
        confirmed.append(finding.model_copy(update={"kind": kind, "severity": _most_common([vote.severity for vote in agreeing])}))
    return confirmed


def _most_common(severities: list[Severity]) -> Severity:
    counts = Counter(severities)
    return max(reversed(WORST_FIRST), key=lambda severity: counts[severity])
