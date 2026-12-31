from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath

from ...git import Git
from .asking import RetryWontHelp, prompt, tagged
from .owners_rules import rules_for

LOCK_FILES = ("*.lock", "package-lock.json", "pnpm-lock.yaml")
LONGEST_DIFF = 600_000
LONGEST_LOCK_DIFF = 100_000
RISK_FILE = ".github/RISK.md"
PLAIN_DIFF = ["-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-textconv", "--no-color"]
PLAIN_DIFF += ["-U3", "--src-prefix=a/", "--dst-prefix=b/"]


@dataclass(frozen=True)
class Change:
    title: str
    description: str
    diff: str
    files: list[str]
    files_in_new_version: list[str]
    binary_files: list[str]
    lock_diff: str
    fingerprint: str
    project_rules: str
    review_rules: str
    risk_rules: str
    new_since_last_review: str | None = None


async def read_change(git: Git, base: str, head: str, title: str, description: str, last_reviewed: str | None = None) -> Change:
    start = (await git("merge-base", base, head)).output.strip()
    without_locks = [f":(exclude,glob)**/{pattern}" for pattern in LOCK_FILES]
    diff = (await git(*PLAIN_DIFF, start, head, "--", ".", *without_locks)).output
    if len(diff) > LONGEST_DIFF:
        raise RetryWontHelp(f"the diff is {len(diff):,} characters; split the pull request below {LONGEST_DIFF:,}")
    files = await _names(git, "--no-renames", start, head)
    locks = [file for file in files if is_lock_file(file)]
    content = (await git(*PLAIN_DIFF, "--raw", "--no-abbrev", "--no-renames", start, head)).output
    return Change(
        title=title,
        description=description,
        diff=diff,
        files=files,
        files_in_new_version=await _names(git, "--find-renames", "--diff-filter=d", start, head) or files,
        binary_files=await _binary_files(git, start, head),
        lock_diff=(await git(*PLAIN_DIFF, start, head, "--", *map(_only, locks))).output[:LONGEST_LOCK_DIFF] if locks else "",
        fingerprint=hashlib.sha256(content.encode()).hexdigest(),
        project_rules=await rules_for(git, base, "CLAUDE.md", files),
        review_rules=await rules_for(git, base, "REVIEW.md", files),
        risk_rules=await git.file_at(base, RISK_FILE),
        new_since_last_review=await _new_since(git, last_reviewed, head, files) if last_reviewed else None,
    )


def is_lock_file(file: str) -> bool:
    return any(PurePosixPath(file).match(pattern) for pattern in LOCK_FILES)


def describe(change: Change) -> str:
    parts = [prompt("about_the_change"), what_changed(change)]
    if change.lock_diff:
        parts.append(tagged("lock_file_diff", change.lock_diff))
    if change.new_since_last_review is not None:
        parts.append(tagged("new_since_last_review", change.new_since_last_review))
    if change.project_rules:
        parts.append(tagged("project_rules", change.project_rules))
    if change.review_rules:
        parts.append(tagged("review_rules", change.review_rules))
    return "\n\n".join(parts)


def what_changed(change: Change) -> str:
    return "\n\n".join(
        [
            tagged("pull_request_title", change.title),
            tagged("pull_request_description", change.description),
            tagged("files", "\n".join(_listed(change, file) for file in change.files)),
            tagged("diff", change.diff),
        ]
    )


def _listed(change: Change, file: str) -> str:
    if file in change.binary_files:
        return f"{file} (binary, so the diff does not show what changed)"
    if is_lock_file(file):
        return f"{file} (lock file, left out of the diff)"
    return file


async def _names(git: Git, *args: str) -> list[str]:
    return [name for name in (await git("diff", "--name-only", "-z", *args)).output.split("\0") if name]


async def _binary_files(git: Git, start: str, head: str) -> list[str]:
    counted = (await git(*PLAIN_DIFF, "--numstat", "-z", "--no-renames", start, head)).output.split("\0")
    return [line.removeprefix("-\t-\t") for line in counted if line.startswith("-\t-\t")]


async def _new_since(git: Git, last_reviewed: str, head: str, files: list[str]) -> str | None:
    known = await git("cat-file", "-e", f"{last_reviewed}^{{commit}}", check=False)
    if not known.ok:
        await git("fetch", "-q", "origin", last_reviewed, check=False)
        known = await git("cat-file", "-e", f"{last_reviewed}^{{commit}}", check=False)
    if not known.ok or not files:
        return None
    return (await git(*PLAIN_DIFF, last_reviewed, head, "--", *map(_only, files))).output


def _only(file: str) -> str:
    return f":(top,literal){file}"
