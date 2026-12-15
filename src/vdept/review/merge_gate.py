from __future__ import annotations

from dataclasses import dataclass

from ..backends.base import BlobStore
from ..github import Opinion, PullActivity, PullRequest, Status, Thread, read_activity
from .storage import PullState, load_state

REVIEW_STATUS = "vd/review"
APPROVAL_STATUS = "vd/approval"


@dataclass(frozen=True)
class Gate:
    is_reviewed: bool
    open_threads: list[Thread]
    objections: list[Opinion]
    people_needed: int
    people: set[str]
    failing: list[str]
    running: list[str]

    @property
    def is_approved(self) -> bool:
        return self.is_reviewed and not self.objections and len(self.people) >= self.people_needed

    @property
    def can_merge(self) -> bool:
        return not self.what_blocks

    @property
    def what_blocks(self) -> list[str]:
        if not self.is_reviewed:
            return ["The newest commit has not been reviewed yet. open_pull_request asks for a review."]
        blocks = []
        if self.open_threads:
            blocks.append(f"{len(self.open_threads)} open review thread(s): fix each one, or close it with a reason.")
        blocks += [f"{objection.person} asked for changes: {objection.text or '(no text)'}" for objection in self.objections]
        if len(self.people) < self.people_needed:
            blocks.append(f"Approval: {self.approval_text}. It has to be given on GitHub, for the newest commit.")
        if self.failing:
            blocks.append(f"Failing checks: {', '.join(self.failing)}.")
        if self.running:
            blocks.append(f"Checks still running: {', '.join(self.running)}.")
        return blocks

    @property
    def approval_text(self) -> str:
        if self.people_needed == 0:
            return "no person needed"
        return f"{len(self.people)} of {self.people_needed} people"

    @property
    def statuses(self) -> dict[str, Status]:
        if not self.is_reviewed:
            return {}
        review = Status("SUCCESS", "Reviewed, nothing open")
        if self.open_threads:
            review = Status("FAILURE", f"{len(self.open_threads)} open review thread(s)")
        approval = Status("SUCCESS" if self.is_approved else "PENDING", self.approval_text.capitalize())
        if self.objections:
            approval = Status("FAILURE", f"Changes requested by {len(self.objections)} people")
        return {REVIEW_STATUS: review, APPROVAL_STATUS: approval}


async def read_gate(blobs: BlobStore, pull: PullRequest, department: str, trusted_authors: list[str]) -> Gate:
    return judge_gate(pull, await load_state(blobs, pull), await read_activity(pull), department, trusted_authors)


def judge_gate(pull: PullRequest, state: PullState | None, activity: PullActivity, department: str, trusted_authors: list[str]) -> Gate:
    reviewed = state if is_reviewed(pull, state) else None
    needed = reviewed.risk.people if reviewed else 1
    people = people_approving(pull, activity.opinions, reviewed.same_content if reviewed else [], department)
    if pull.author in trusted_authors and pull.author_is_person and pull.author != department and activity.commit_authors == {pull.author}:
        people.add(pull.author)
    from_trusted = activity.commit_authors <= {*trusted_authors, *([""] if pull.author == department else [])}
    ours = (REVIEW_STATUS, APPROVAL_STATUS)
    return Gate(
        is_reviewed=reviewed is not None,
        open_threads=[thread for thread in activity.threads if thread.is_open],
        objections=[opinion for opinion in activity.opinions if opinion.state == "CHANGES_REQUESTED" and opinion.person != department],
        people_needed=needed if pull.author in trusted_authors and from_trusted else max(needed, 1),
        people=people,
        failing=[name for name in activity.failing if name not in ours],
        running=[name for name in activity.running if name not in ours],
    )


def is_reviewed(pull: PullRequest, state: PullState | None) -> bool:
    return state is not None and (state.commit, state.base_branch) == (pull.head, pull.base_branch)


def people_approving(pull: PullRequest, opinions: list[Opinion], same_content: list[str], department: str) -> set[str]:
    return {
        opinion.person
        for opinion in opinions
        if opinion.state == "APPROVED"
        and opinion.commit in (pull.head, *same_content)
        and opinion.is_person
        and opinion.person not in (department, pull.author)
    }
