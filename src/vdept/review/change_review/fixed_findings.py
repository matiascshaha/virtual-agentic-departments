from __future__ import annotations

from pydantic import BaseModel

from ..asking import Asker, prompt, tagged


class Verdict(BaseModel):
    id: int
    evidence: str
    fixed: bool


class Verdicts(BaseModel):
    verdicts: list[Verdict]


async def which_are_fixed(asker: Asker, about: str, open_findings: list[str]) -> list[int]:
    if not open_findings:
        return []
    listed = "\n".join(f'<finding id="{i}">\n{text}\n</finding>' for i, text in enumerate(open_findings))
    answer = await asker.ask("\n\n".join([about, tagged("open_findings", listed), prompt("fixed")]), Verdicts)
    return sorted({v.id for v in answer.verdicts if v.fixed and 0 <= v.id < len(open_findings)})
