from __future__ import annotations

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import PurePosixPath

from ...git import Git
from .asking import RetryWontHelp, prompt, tagged
from .owners_rules import rules_for

LOCK_FILES = ("*.lock", "package-lock.json", "pnpm-lock.yaml")
LONGEST_DIFF = 600_000
LONGEST_LOCK_DIFF = 100_000
FILE_IN_DIFF = re.compile(r"^(?=diff --git )", re.MULTILINE)  # a line of code in a diff starts with a space, + or -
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
    has_moved: bool = False  # it starts at another commit of the base than at the last review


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
        new_since_last_review=(new := await _new_since(git, last_reviewed, head, files) if last_reviewed else None),
        has_moved=new is not None and (await git("merge-base", base, last_reviewed)).output.strip() != start,
    )


def is_lock_file(file: str) -> bool:
    return any(PurePosixPath(file).match(pattern) for pattern in LOCK_FILES)


def describe(change: Change, about: Collection[str] | None = None) -> str:
    """The change for one session, which pays for the diff again with every step it takes. So it gets what it needs: what is new since
    the last review, or the diff of the files that its question is ``about``. It can open everything else in the checkout."""
    if about is None:
        # Code of the base that the change undoes by merging it wrongly is not in what is new since the last review.
        about = change.files if change.new_since_last_review is None or change.has_moved else []
    parts = [prompt("about_the_change"), *_named(change)]
    if diff := diff_of(change.diff, about):
        parts.append(tagged("diff", diff))
    if change.lock_diff and any(is_lock_file(file) for file in about):
        parts.append(tagged("lock_file_diff", change.lock_diff))
    if change.new_since_last_review is not None:
        parts.append(tagged("new_since_last_review", change.new_since_last_review))
    if change.project_rules:
        parts.append(tagged("project_rules", change.project_rules))
    if change.review_rules:
        parts.append(tagged("review_rules", change.review_rules))
    return "\n\n".join(parts)


def what_changed(change: Change) -> str:
    return "\n\n".join([*_named(change), tagged("diff", change.diff)])


def diff_of(diff: str, files: Collection[str]) -> str:
    """The parts of a diff that are about these files, under their old or their new name."""
    names = [name for file in files for name in (f" a/{file} ", f" b/{file} ")]
    parts = [(part.partition("\n")[0] + " ", part) for part in FILE_IN_DIFF.split(diff)]
    # git puts a name with odd characters in quotes. Better a part too many than one that is missing.
    return "".join(part for header, part in parts if names and ('"' in header or any(name in header for name in names)))


def _named(change: Change) -> list[str]:
    return [
        tagged("pull_request_title", change.title),
        tagged("pull_request_description", change.description),
        tagged("files", "\n".join(_listed(change, file) for file in change.files)),
    ]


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
