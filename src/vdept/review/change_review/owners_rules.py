from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel

from ...git import Git
from ..asking import Asker, prompt, tagged
from .findings import Finding, numbered


class RulesCheck(BaseModel):
    reason: str
    against_the_rules: list[int]


async def rules_for(git: Git, commit: str, name: str, files: list[str]) -> str:
    places = {PurePosixPath(".")} | {parent for file in files for parent in PurePosixPath(file).parents}
    found = []
    for place in sorted(places, key=lambda p: (len(p.parts), str(p))):
        if text := (await git.file_at(commit, str(place / name))).strip():
            found.append(f"From {place / name}:\n\n{text}")
    return "\n\n".join(found)


async def drop_against_review_rules(asker: Asker, review_rules: str, findings: list[Finding]) -> list[Finding]:
    if not findings or not review_rules:
        return findings
    question = "\n\n".join(
        [tagged("review_rules", review_rules), tagged("reported_findings", numbered(findings)), prompt("follows_review_rules")]
    )
    dropped = set((await asker.ask(question, RulesCheck, effort="medium")).against_the_rules)
    return [finding for i, finding in enumerate(findings) if i not in dropped]
