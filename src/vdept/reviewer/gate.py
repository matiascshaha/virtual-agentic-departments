"""Whether a pull request passes: every thread is closed, and enough people approved."""

from __future__ import annotations

from dataclasses import dataclass

from ..github import Thread
from .checks import Check
from .memory import Reviewed
from .pulls import PullActivity, PullRequest

REVIEW = "vd/review"
APPROVAL = "vd/approval"
WAITING = "Waiting"  # how the title starts while the Claude plan is at its limit
UNFINISHED = "The review could not finish. A new commit starts it again"
CLAUDE = "claude"  # the GitHub account that Claude Code commits as


@dataclass(frozen=True)
class Gate:
    open_threads: list[Thread]
    objections: list[str]  # who asked for changes
    people_needed: int
    people: set[str]  # who approved

    @property
    def review(self) -> Check:
        if self.open_threads:
            return Check("failure", f"{len(self.open_threads)} open thread(s): fix each one, or reply with a reason")
        return Check("success", "Reviewed, nothing open")

    @property
    def approval(self) -> Check:
        if self.objections:
            return Check("failure", f"Changes requested by {', '.join(sorted(self.objections))}")
        if self.people_needed == 0:
            return Check("success", "No person has to approve")
        enough = len(self.people) >= self.people_needed
        return Check("success" if enough else "pending", f"{len(self.people)} of {self.people_needed} approvals")


def judge(pull: PullRequest, reviewed: Reviewed, activity: PullActivity, me: str, trusted_authors: set[str]) -> Gate:
    approved = {
        opinion.person
        for opinion in activity.opinions
        if opinion.state == "APPROVED"
        and opinion.is_person
        and opinion.commit in reviewed.same_content
        and opinion.person not in (me, pull.author)
    }
    is_trusted = pull.author in trusted_authors
    if is_trusted and pull.author_is_person and activity.commit_authors <= {pull.author, CLAUDE}:  # whoever directs Claude answers for it
        approved.add(pull.author)
    # The department's agents commit with an email that no GitHub account has. A person's own pull request has no such excuse.
    known = {*trusted_authors, CLAUDE if pull.author_is_person else ""}
    is_lighter_path = is_trusted and activity.commit_authors <= known
    return Gate(
        open_threads=[thread for thread in activity.threads if thread.is_open],
        objections=[opinion.person for opinion in activity.opinions if opinion.state == "CHANGES_REQUESTED" and opinion.person != me],
        people_needed=reviewed.risk.people if is_lighter_path else max(reviewed.risk.people, 1),
        people=approved,
    )
