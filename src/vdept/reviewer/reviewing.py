"""One round on one pull request: check out its code, review it, and write down what to post."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path

from ..git import Git
from ..github import FIXED, FROM_REVIEWER, says_fixed
from .client import GitHub
from .comments import MAX_ROUNDS, comment_on, summary
from .memory import Memory, Reviewed, ToPost
from .pulls import PullActivity, PullRequest, post_review, reply
from .review.asking import Asker
from .review.change import Change, read_change
from .review.diff_lines import commentable_lines
from .review.logic import ChangeReview, review_change
from .review.risk import Risk, Tier


async def review_round(
    asker: Asker, git: Git, pull: PullRequest, activity: PullActivity, last: Reviewed | None, me: str, most_people: int
) -> Memory:
    same_base = last is not None and last.base_branch == pull.base_branch
    only_since = last.commit if same_base and last.round >= MAX_ROUNDS else None
    change = await check_out(git, pull, f"origin/{pull.base_branch}", only_since)
    if same_base and last.fingerprint == change.fingerprint:
        same = [*last.same_content, pull.head]
        return Memory(reviewed=last.model_copy(update={"commit": pull.head, "same_content": same}))

    still_open = [thread for thread in activity.threads if thread.is_open and thread.author == me]
    # One that was fixed is not listed: when the bug comes back, it is news again.
    were_fixed = [t for t in activity.threads if any(says_fixed(comment, t.comments[0]) for comment in t.comments)]
    posted_before = [thread.conversation for thread in activity.threads if thread not in were_fixed]
    if change.files:
        review = await review_change(asker, change, posted_before, [thread.conversation for thread in still_open])
    else:
        nothing = Risk(tier=Tier.LOW, people=0, reason="The pull request changes nothing.")
        review = ChangeReview([], 0, list(range(len(still_open))), nothing)
    risk = review.risk.model_copy(update={"people": min(review.risk.people, most_people)})
    review = ChangeReview(review.findings, review.nits_left_out, review.fixed, risk)
    number = last.round + 1 if last else 1
    lines = commentable_lines(change.diff)
    return Memory(
        reviewed=Reviewed(
            pull=pull.number,
            round=number,
            commit=pull.head,
            base_branch=pull.base_branch,
            fingerprint=change.fingerprint,
            same_content=[pull.head],
            risk=risk,
        ),
        to_post=ToPost(
            summary=f"{summary(review, len(still_open) - len(review.fixed), number, pull.head, asker.spent_usd)}\n\n{FROM_REVIEWER}",
            comments=[comment_on(finding, lines, change.files_in_new_version) for finding in review.findings],
            fixed_threads=[still_open[i].id for i in review.fixed],
        ),
    )


async def check_out(git: Git, pull: PullRequest, base: str, only_since: str | None = None) -> Change:
    await git("fetch", "-q", "origin", f"pull/{pull.number}/head")
    # Read before the checkout, so a .gitattributes in the pull request cannot hide its own changes from the diff.
    change = await read_change(git, base, pull.head, pull.title, pull.description, only_since)
    await git("checkout", "-q", "--detach", pull.head)
    return change


async def post(github: GitHub, pull: PullRequest, to_post: ToPost, activity: PullActivity) -> None:
    """Can run again when it stopped halfway: what is on GitHub already is not posted twice."""
    for thread in activity.threads:
        if thread.is_open and thread.id in to_post.fixed_threads:
            await reply(github, thread.id, f"{FIXED}{pull.head[:7]}.")
    already_there = {thread.comments[0].text.strip() for thread in activity.threads if thread.is_open}
    comments = [comment for comment in to_post.comments if comment.text.strip() not in already_there]
    await post_review(github, pull, to_post.summary, comments)


async def clone(url: str, folder: Path, login: dict[str, str] | None = None) -> Git:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    git = Git(folder, "reviewer")
    git.env |= login or {}
    await git("clone", "-q", url, ".")
    return git


def login_with(token: str) -> dict[str, str]:
    """The token goes to git in its environment, never into the checkout, which the reviewing Claude sessions can read."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }
