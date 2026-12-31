"""VD merges its own pull requests, with ``merged_by: vd`` in project.yaml (R40).

Each pull request is looked at about once a minute (pull_news.py). The first time that nothing stands in the way, VD only notes the
commit, because GitHub needs a moment to start its checks. The next time it merges that same commit.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from ..github import FROM_US, GitHubError, PullActivity, merge_pull
from ..records.base import FOR_PERSON, VD_MERGES, Agent, Pull
from ..reviewer.gate import APPROVAL, REVIEW, UNFINISHED, WAITING
from .shared import Runtime, log

LONGEST_WAIT = 2 * 3600  # seconds that VD waits for the reviewer without news. A review that is tried again can take one
LONGEST_LIMIT = (
    24 * 3600
)  # the same while its check says that the Claude plan is at its limit. A reviewer that stopped leaves that text too


@dataclass
class Step:
    note: str = ""  # a key to keep with the pull request
    is_merged: bool = False
    for_person: str = ""  # why VD leaves it to the person


def keys_for(rt: Runtime, keys: list[str]) -> list[str]:
    """What is noted about a pull request, with the note that tells who merges it."""
    others = [key for key in keys if key != VD_MERGES]
    return [*others, VD_MERGES] if rt.project.merged_by == "vd" else others


async def merge_when_ready(rt: Runtime, repo: str, pull: Pull, author: Agent, activity: PullActivity) -> Step:
    """Merge an open pull request that has no news, or say what to note about it. ``repo`` is its name on GitHub."""
    if rt.project.merged_by != "vd" or FOR_PERSON in pull.told or await _has_to_wait(rt, pull, author, activity):
        return Step()
    is_reviewed = reviewer_of(rt, repo) is not None
    if any(thread.is_unanswered and not (is_reviewed and thread.is_finding) for thread in activity.threads):
        return Step()
    if not pull.has_passed:
        return Step(for_person="it did not pass its checks and the code review, and its manager let it through")
    if _person_wrote(activity):
        return Step(for_person="a person wrote on it")
    if is_reviewed and (step := _heed_reviewer(pull, activity)):
        return step
    ready, refused = f"ready:{pull.commit}", f"refused:{pull.commit}"
    if ready not in pull.told:
        return Step(note=ready)
    try:
        await merge_pull(repo, pull.number, pull.commit)
    except GitHubError as e:
        log.warning("could not merge %s: %s", pull.url, e)
        if not e.is_refusal:
            return Step()
        # Once can be bad luck, such as another merge at the same moment.
        return Step(for_person=f"GitHub refuses to merge it: {e}") if refused in pull.told else Step(note=refused)
    return Step(is_merged=True)


def reviewer_of(rt: Runtime, repo: str) -> int | None:
    """The GitHub App of the department's reviewer (R40), when it reviews in this repo."""
    asked = rt.project.pull_reviews
    accounts = {account.lower() for account in asked.accounts}
    is_on = any(name in rt.project.agents and agent.is_reviewer for name, agent in rt.agents.items())
    return asked.app_id if is_on and (not accounts or repo.split("/")[0].lower() in accounts) else None


def _heed_reviewer(pull: Pull, activity: PullActivity) -> Step | None:
    """None when the reviewer passed the commit, and enough people approved it."""
    review, approval = activity.verdicts.get(REVIEW), activity.verdicts.get(APPROVAL)
    if review and review.title == UNFINISHED:
        return Step(for_person="the reviewer could not finish its review")
    if review and approval and review.state == "success" and approval.state != "failure":
        return None if approval.state == "success" else Step(for_person=f"its risk asks for a person ({approval.title})")
    says = "" if review is None else approval.title if approval and review.state == "success" else review.title
    waits_for = f"{pull.commit}:{says}"
    last_wait = next((key for key in reversed(pull.told) if key.startswith("waits:")), "waits:0:")
    _, since, waited_for = last_wait.split(":", 2)
    if waited_for != waits_for:  # each time that the check says something else, the wait starts again
        return Step(note=f"waits:{time.time():.0f}:{waits_for}")
    if time.time() - float(since) < (LONGEST_LIMIT if says.startswith(WAITING) else LONGEST_WAIT):
        return Step()
    if review is None:
        return Step(for_person="the reviewer did not start on it. Its GitHub App may not be installed on this repo")
    return Step(for_person=f"the reviewer has not passed it for too long. Its check says: {says}")


async def _has_to_wait(rt: Runtime, pull: Pull, author: Agent, activity: PullActivity) -> bool:
    if pull.is_held or activity.is_draft or activity.head != pull.commit or activity.has_conflict or activity.failing or activity.running:
        return True
    if author.role in rt.registry.managers():
        return author.status != "done" and await rt.backend.bus.has_messages(rt.names.mailbox(author.id))
    if author.status == "blocked":  # it could not fix what was found, unless its manager let the change through as it is
        return pull.has_passed
    return author.status != "done"  # it can be fixing what was found, or have a next task on the same branch


def _person_wrote(activity: PullActivity) -> bool:
    in_threads = [comment for thread in activity.threads if thread.is_open for comment in thread.comments]
    return any(comment.is_person and FROM_US not in comment.text for comment in [*in_threads, *activity.remarks])
