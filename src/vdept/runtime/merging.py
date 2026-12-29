"""VD merges its own pull requests, until the PR bot does it (R40).

A stopgap that is on with ``merged_by: vd`` in project.yaml. To take it out, delete this file and whatever names it, ``merged_by``,
``VD_MERGES`` or ``FOR_PERSON``.

Each pull request is looked at about once a minute (pull_news.py). The first time that nothing stands in the way, VD only notes the
commit, because GitHub needs a moment to start its checks. The next time it merges that same commit.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..github import FROM_US, GitHubError, PullActivity, merge_pull
from ..records.base import FOR_PERSON, VD_MERGES, Agent, Pull
from .shared import Runtime, log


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
    if not pull.has_passed:
        return Step(for_person="it did not pass its checks and the code review, and its manager let it through")
    if _person_wrote(activity):
        return Step(for_person="a person wrote on it")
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


async def _has_to_wait(rt: Runtime, pull: Pull, author: Agent, activity: PullActivity) -> bool:
    if pull.is_held or activity.is_draft or activity.head != pull.commit or activity.has_conflict or activity.failing or activity.running:
        return True
    if any(thread.is_open and FROM_US not in thread.comments[-1].text for thread in activity.threads):
        return True
    if author.role in rt.registry.managers():
        return author.status != "done" and await rt.backend.bus.has_messages(rt.names.mailbox(author.id))
    if author.status == "blocked":  # it could not fix what was found, unless its manager let the change through as it is
        return pull.has_passed
    return author.status != "done"  # it can be fixing what was found, or have a next task on the same branch


def _person_wrote(activity: PullActivity) -> bool:
    in_threads = [comment for thread in activity.threads if thread.is_open for comment in thread.comments]
    return any(comment.is_person and FROM_US not in comment.text for comment in [*in_threads, *activity.remarks])
