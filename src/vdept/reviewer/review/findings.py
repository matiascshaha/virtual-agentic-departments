from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class Severity(StrEnum):
    IMPORTANT = "Important"
    NIT = "Nit"
    PRE_EXISTING = "Pre-existing"


class Kind(StrEnum):
    BUG = "bug"
    SECURITY = "security"
    BROKEN_RULE = "broken_rule"
    STYLE = "style"
    DIAGNOSTIC = "diagnostic"
    CLEANUP = "cleanup"


class Finding(BaseModel):
    file: str = Field(description="path from the repo root")
    line: int = Field(description="line in the new version of the file where the problem is")
    title: str = Field(description="the problem in one short sentence")
    problem: str = Field(description="what goes wrong, for which input or state")
    evidence: str = Field(description="the file:line references you read that prove it")
    fix: str = Field(description="what to change")
    other_places: list[str] = Field(description="file:line of every other instance of the same problem in this change")
    kind: Kind
    severity: Severity


class Findings(BaseModel):
    findings: list[Finding]


WORST_FIRST = [Severity.IMPORTANT, Severity.NIT, Severity.PRE_EXISTING]


def by_severity(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda finding: WORST_FIRST.index(finding.severity))


def files_of(findings: list[Finding]) -> set[str]:
    return {place.partition(":")[0] for finding in findings for place in [finding.file, *finding.other_places]}


def numbered(findings: list[Finding]) -> str:
    return "\n".join(f'<finding id="{i}">\n{finding.model_dump_json(indent=1)}\n</finding>' for i, finding in enumerate(findings))
