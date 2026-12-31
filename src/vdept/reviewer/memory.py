"""What the reviewer remembers about a pull request. It is kept in the reviewer's own check on the commit, so there is no database, and only the
reviewer can change it."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, ValidationError

from .checks import LONGEST_TEXT, Check
from .pulls import NewComment, PullRequest
from .review.risk import Risk

HIDDEN = re.compile(r"<!-- vd-reviewer (\{.*\}) -->")


class Reviewed(BaseModel):
    """A commit that was reviewed."""

    pull: int  # two pull requests can have the same commit
    round: int
    commit: str
    base_branch: str
    fingerprint: str  # of the whole change, so a rebase that changes nothing is not reviewed again
    same_content: list[str]  # the commits that have it, because an approval of one counts for all
    risk: Risk

    def is_of(self, pull: PullRequest) -> bool:
        return (self.pull, self.commit, self.base_branch) == (pull.number, pull.head, pull.base_branch)


class ToPost(BaseModel):
    """A review that is paid for and may not be on GitHub yet."""

    summary: str
    comments: list[NewComment] = Field(default_factory=list)
    fixed_threads: list[str] = Field(default_factory=list)


class Memory(BaseModel):
    reviewed: Reviewed
    to_post: ToPost | None = None


def write(memory: Memory) -> str:
    """Hidden in the check's text. A review too long for it is not remembered, and is paid for again if posting it fails."""
    text = _hide(memory)
    return text if len(text) <= LONGEST_TEXT else ""


def read(check: Check | None) -> Memory | None:
    found = HIDDEN.search(check.text) if check else None
    try:
        return Memory.model_validate_json(found[1]) if found else None
    except ValidationError:
        return None  # an older version wrote it


def _hide(memory: Memory) -> str:
    return f"<!-- vd-reviewer {memory.model_dump_json().replace('>', chr(92) + 'u003e')} -->"
