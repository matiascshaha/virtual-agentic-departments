from __future__ import annotations

from pydantic import BaseModel

from ..asking import Asker, prompt, tagged
from .findings import Finding, numbered


class Groups(BaseModel):
    groups: list[list[int]]
    already_posted: list[int]


async def drop_repeats(asker: Asker, findings: list[Finding], posted_before: list[str]) -> list[Finding]:
    if not findings or (len(findings) == 1 and not posted_before):
        return findings
    posted = "\n\n---\n\n".join(posted_before) or "(none)"
    question = "\n\n".join([tagged("reported_findings", numbered(findings)), tagged("posted_before", posted), prompt("repeats")])
    answer = await asker.ask(question, Groups, effort="medium")
    return [findings[i] for i in distinct(len(findings), answer)]


def distinct(count: int, answer: Groups) -> list[int]:
    posted = set(answer.already_posted)
    kept: list[int] = []
    seen: set[int] = set()
    for group in answer.groups:
        known = [i for i in group if 0 <= i < count and i not in seen]
        seen.update(known)
        if known and not posted.intersection(known):
            kept.append(known[0])
    return kept + [i for i in range(count) if i not in seen and i not in posted]
