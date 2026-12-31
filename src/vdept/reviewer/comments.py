"""What the reviewer writes on a pull request."""

from __future__ import annotations

from collections import Counter

from ..github import Thread
from .pulls import NewComment
from .review.diff_lines import DiffLine, closest
from .review.findings import WORST_FIRST, Finding, Kind, Severity
from .review.logic import ChangeReview

MAX_ROUNDS = 3
BADGES = {Severity.IMPORTANT: "🔴 **Important**", Severity.NIT: "🟡 **Nit**", Severity.PRE_EXISTING: "🟣 **Pre-existing**"}
FIXED = "Fixed in "
STEP_BACK = (
    f"**This change has had {MAX_ROUNDS} rounds of review.** Before pushing another fix, step back and reconsider the "
    "approach. Problems that keep coming back usually mean the design has to change, not one more line. "
    "From here on, only the new part of the change is reviewed."
)


def finding_comment(finding: Finding, shown_at: DiffLine | None = None) -> str:
    security = " · Security" if finding.kind == Kind.SECURITY else ""
    parts = [f"{BADGES[finding.severity]}{security}: {finding.title}"]
    if shown_at is None or (shown_at.path, shown_at.line) != (finding.file, finding.line):
        parts.append(f"At `{finding.file}:{finding.line}`.")
    parts += [finding.problem, f"**Fix:** {finding.fix}"]
    if finding.other_places:
        parts.append("**Same problem at:** " + ", ".join(f"`{place}`" for place in finding.other_places))
    parts.append(f"<details><summary>Evidence</summary>\n\n{finding.evidence}\n\n</details>")
    return "\n\n".join(parts)


def comment_on(finding: Finding, lines: list[DiffLine], files: list[str]) -> NewComment:
    if place := closest(lines, finding.file, finding.line):
        return NewComment(path=place.path, line=place.line, side=place.side, text=finding_comment(finding, place))
    file = finding.file if finding.file in files else files[0]
    return NewComment(path=file, line=None, side="RIGHT", text=finding_comment(finding))


def was_fixed(thread: Thread, me: str) -> bool:
    return any(comment.author == me and comment.text.startswith(FIXED) for comment in thread.comments[1:])


def summary(review: ChangeReview, still_open: int, round_number: int, commit: str, spent_usd: float) -> str:
    """``still_open`` counts the reviewer's comments from earlier rounds that this change does not fix."""
    findings, risk = review.findings, review.risk
    parts = [f"**{headline(findings)}**"]
    if findings:
        parts.append(
            "\n".join(
                f"{i}. {BADGES[finding.severity]}: {finding.title} (`{finding.file}:{finding.line}`)"
                for i, finding in enumerate(findings, 1)
            )
        )
        parts.append("Fix each one, or reply in its thread with a short reason. The review passes once every thread is closed.")
    if review.nits_left_out:
        parts.append(f"{review.nits_left_out} smaller point(s) are left out.")
    if review.fixed or still_open:
        parts.append(f"From earlier rounds: {len(review.fixed)} fixed, {still_open} still open.")
    if round_number >= MAX_ROUNDS and (findings or still_open):
        parts.append(STEP_BACK)
    parts.append(f"**Risk: {risk.tier}**, {people_needed(risk.people)}. {risk.reason}")
    parts.append(f"<sub>Round {round_number} · {commit[:7]} · about ${spent_usd:.2f} at API prices</sub>")
    return "\n\n".join(parts)


def people_needed(count: int) -> str:
    return {0: "no person has to approve", 1: "one person has to approve"}.get(count, f"{count} people have to approve")


def headline(findings: list[Finding]) -> str:
    if not findings:
        return "0 findings. There is nothing to fix."
    counts = Counter(finding.severity for finding in findings)
    each = ", ".join(f"{counts[severity]} {severity}" for severity in WORST_FIRST if counts[severity])
    return f"{len(findings)} finding{'' if len(findings) == 1 else 's'}: {each}."
