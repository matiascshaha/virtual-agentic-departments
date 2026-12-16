from __future__ import annotations

from ..asking import Asker, prompt, together
from .findings import Finding, Findings

CHANGE_QUESTIONS = ["solves_its_problem", "fits_the_system", "breaks_something_else", "security"]
EXISTING_CODE_QUESTIONS = ["breaks_in_use", "security"]


async def find(asker: Asker, about: str, questions: list[str], effort: str) -> list[Finding]:
    parts = asker.split_budget(*[1 / len(questions)] * len(questions))
    answers = await together(
        *(
            part.ask("\n\n".join([about, prompt(question), prompt("report"), prompt("severities")]), Findings, effort)
            for part, question in zip(parts, questions, strict=True)
        )
    )
    return [finding for answer in answers for finding in answer.findings]
