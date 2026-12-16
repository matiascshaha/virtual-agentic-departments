from __future__ import annotations

from datetime import date

from ..git import Git
from ..github import is_public, open_issue
from .asking import Asker, prompt, tagged
from .change_review.finders import EXISTING_CODE_QUESTIONS
from .change_review.findings import Finding, Kind
from .change_review.logic import Depth, find_and_vote
from .change_review.owners_rules import drop_against_review_rules, rules_for
from .comments import finding_comment

FILES_A_NIGHT = 20
CODE = (".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".kt", ".swift", ".rb", ".sh", ".sql", ".tf", ".yaml", ".yml")


def files_for_tonight(tracked: list[str], last_file: str) -> list[str]:
    code = sorted(name for name in tracked if name.endswith(CODE))
    return [name for name in code if name > last_file][:FILES_A_NIGHT] or code[:FILES_A_NIGHT]


async def find_bugs_in_existing_code(asker: Asker, git: Git, files: list[str], depth: Depth, posted_before: list[str]) -> list[Finding]:
    project_rules = await rules_for(git, "HEAD", "CLAUDE.md", files)
    review_rules = await rules_for(git, "HEAD", "REVIEW.md", files)
    about = "\n\n".join(
        [
            prompt("existing_code"),
            tagged("files", "\n".join(files)),
            tagged("project_rules", project_rules or "(none)"),
            tagged("review_rules", review_rules or "(none)"),
        ]
    )
    found = await find_and_vote(asker, about, EXISTING_CODE_QUESTIONS, depth, posted_before)
    return await drop_against_review_rules(asker, review_rules, found)


async def post_issue(repo: str, tonight: date, findings: list[Finding]) -> list[Finding]:
    held_back = [finding for finding in findings if finding.kind == Kind.SECURITY] if await is_public(repo) else []
    parts = [finding_comment(finding) for finding in findings if finding not in held_back]
    if held_back:
        parts.append(f"{len(held_back)} security finding(s) are left out because this repo is public. They are in the reviewer's log.")
    count = f"{len(findings)} bug{'' if len(findings) == 1 else 's'} in existing code"
    await open_issue(repo, f"Nightly review {tonight.isoformat()}: {count}", "\n\n---\n\n".join(parts))
    return held_back
