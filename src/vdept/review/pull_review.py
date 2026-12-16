from __future__ import annotations

from ..git import Git
from ..github import PullRequest, close_thread, post_review, read_activity
from .asking import Asker
from .change_review.change import Change, read_change
from .change_review.logic import Depth, review_change
from .change_review.risk import Risk, Tier
from .comments import FIXED, MAX_ROUNDS, comment_on, summary, was_fixed
from .diff_lines import commentable_lines
from .storage import FinishedReview, PullState


async def review_pull(
    asker: Asker, git: Git, pull: PullRequest, depth: Depth, last: PullState | None, department: str, most_people: int
) -> FinishedReview:
    same_base = last is not None and last.base_branch == pull.base_branch
    reviewed_before = last.commit if same_base and last.round >= MAX_ROUNDS else None
    await git("fetch", "-q", "origin", f"pull/{pull.number}/head")
    # Read before the checkout, so a .gitattributes in the pull request cannot hide its own changes from the diff.
    change = await read_change(git, f"origin/{pull.base_branch}", pull.head, pull.title, pull.description, reviewed_before)
    await git("checkout", "-q", "--detach", pull.head)
    if same_base and last.fingerprint == change.fingerprint:
        return FinishedReview(state=last.model_copy(update={"commit": pull.head, "same_content": [*last.same_content, pull.head]}))

    number = last.round + 1 if last else 1
    if not change.files:
        risk = Risk(tier=Tier.LOW, people=0, reason="The pull request changes nothing.")
        return FinishedReview(state=_state(pull, change, number, risk), summary=summary([], 0, 0, risk, number, pull.head, 0))

    threads = (await read_activity(pull)).threads
    still_open = [thread for thread in threads if thread.is_open and thread.author == department]
    posted_before = [thread.conversation for thread in threads if not was_fixed(thread, department)]
    review = await review_change(asker, change, depth, posted_before, [thread.conversation for thread in still_open])
    risk = review.risk.model_copy(update={"people": min(review.risk.people, most_people)})
    text = summary(review.findings, len(review.fixed), len(still_open) - len(review.fixed), risk, number, pull.head, asker.spent_usd)
    lines = commentable_lines(change.diff)
    return FinishedReview(
        state=_state(pull, change, number, risk),
        summary=text,
        comments=[comment_on(finding, lines, change.files_on_github) for finding in review.findings],
        fixed_threads=[still_open[i].id for i in review.fixed],
    )


def _state(pull: PullRequest, change: Change, number: int, risk: Risk) -> PullState:
    return PullState(
        round=number,
        commit=pull.head,
        base_branch=pull.base_branch,
        fingerprint=change.fingerprint,
        same_content=[pull.head],
        risk=risk,
    )


async def post_finished_review(pull: PullRequest, finished: FinishedReview) -> None:
    if not finished.summary:
        return
    threads = (await read_activity(pull)).threads
    for thread in threads:
        if thread.is_open and thread.id in finished.fixed_threads:
            await close_thread(thread.id, f"{FIXED}{pull.head[:7]}.")
    already_there = {thread.comments[0].text.strip() for thread in threads if thread.is_open}
    await post_review(pull, finished.summary, [comment for comment in finished.comments if comment.text.strip() not in already_there])
