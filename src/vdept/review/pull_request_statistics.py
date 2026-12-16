from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from statistics import mean, median, quantiles

from pydantic import BaseModel

from ..github import PullRequest, SubmittedReview, Thread, read_activity, read_merged_pulls, read_submitted_reviews
from .asking import Asker, prompt, tagged
from .comments import ROUND_MARK, was_fixed
from .incidents import Incident, caused_by, layers, read_incidents

REVERT_TITLES = ("revert ", 'revert"', "revert:")
MANY_ROUNDS = 5


class Response(StrEnum):
    FIXED = "fixed"
    WRONG = "wrong"
    INTENTIONAL = "intentional"
    DID_NOT_MATTER = "did_not_matter"


class ThreadResponse(BaseModel):
    id: int
    response: Response


class ThreadResponses(BaseModel):
    threads: list[ThreadResponse]


@dataclass
class PullStatistics:
    pulls: int = 0
    reverts: int = 0
    incidents: list[Incident] = field(default_factory=list)
    approvals: list[int] = field(default_factory=list)
    human_comments: int = 0
    hours_waiting: list[float] = field(default_factory=list)
    rounds: list[int] = field(default_factory=list)
    fixed: int = 0
    closed_unfixed: list[Thread] = field(default_factory=list)


async def read_statistics(repo: str, last: int) -> PullStatistics:
    statistics, merged = PullStatistics(), await read_merged_pulls(repo, last)
    for pull in merged:
        add_pull(statistics, pull, await read_submitted_reviews(pull), (await read_activity(pull)).threads)
    statistics.incidents = caused_by(await read_incidents(repo), {pull.number for pull in merged})
    return statistics


def add_pull(statistics: PullStatistics, pull: PullRequest, reviews: list[SubmittedReview], threads: list[Thread]) -> None:
    rounds = [review for review in reviews if ROUND_MARK in review.text]
    department = rounds[0].author if rounds else ""
    by_people = [review for review in reviews if review.is_person and review.author != department]
    approvals = [review for review in by_people if review.state == "APPROVED"]
    statistics.pulls += 1
    statistics.reverts += pull.title.lower().startswith(REVERT_TITLES)
    statistics.approvals.append(len({review.author for review in approvals}))
    statistics.human_comments += sum(bool(review.text) for review in by_people)
    statistics.human_comments += sum(c.is_person and c.author != department for thread in threads for c in thread.comments)
    if rounds:
        statistics.rounds.append(len(rounds))
    if approvals and (before := [review.at for review in rounds if review.at < approvals[0].at]):
        statistics.hours_waiting.append(_hours_between(before[-1], approvals[0].at))
    closed = [thread for thread in threads if thread.author == department and not thread.is_open]
    unfixed = [thread for thread in closed if not was_fixed(thread, department)]
    statistics.fixed += len(closed) - len(unfixed)
    statistics.closed_unfixed += unfixed


async def count_responses(asker: Asker, statistics: PullStatistics) -> Counter[Response]:
    counts = Counter({Response.FIXED: statistics.fixed})
    if statistics.closed_unfixed:
        listed = "\n".join(f'<thread id="{i}">\n{thread.conversation}\n</thread>' for i, thread in enumerate(statistics.closed_unfixed))
        answer = await asker.ask("\n\n".join([tagged("threads", listed), prompt("responses")]), ThreadResponses, effort="low")
        counts.update(thread.response for thread in answer.threads)
    return counts


def statistics_text(repo: str, statistics: PullStatistics, responses: Counter[Response]) -> str:
    if not statistics.pulls:
        return f"{repo}: no merged pull requests."
    share = statistics.reverts / statistics.pulls
    lines = [
        f"{repo}: the last {statistics.pulls} merged pull requests",
        f"  Reverts            {statistics.reverts} ({share:.0%}). If this rises, the rest does not count as saved time.",
        f"  Incidents          {len(statistics.incidents)} ({len(statistics.incidents) / statistics.pulls:.0%}), from issues labelled incident{_by_layer(statistics)}",
        f"  People approving   median {median(statistics.approvals):g}, 95th percentile {_p95(statistics.approvals):g}",
        f"  Comments by people {statistics.human_comments}",
    ]
    if statistics.hours_waiting:
        lines.append(f"  Waiting on people  median {median(statistics.hours_waiting):.1f} hours")
    if rounds := statistics.rounds:
        many = sum(count >= MANY_ROUNDS for count in rounds) / len(rounds)
        lines.append(f"  Rounds to pass     mean {mean(rounds):.2f}; {many:.0%} needed {MANY_ROUNDS} or more")
    if answered := responses.total():
        each = ", ".join(f"{responses[response] / answered:.0%} {response.replace('_', ' ')}" for response in Response)
        lines.append(f"  Findings answered  {answered}: {each}")
    return "\n".join(lines)


def _p95(values: list[int]) -> float:
    return quantiles(values, n=20, method="inclusive")[-1] if len(values) > 1 else values[0]


def _hours_between(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 3600


def _by_layer(statistics: PullStatistics) -> str:
    counted = layers(statistics.incidents)
    return ". Should have been caught by: " + ", ".join(f"{layer} {n}" for layer, n in counted.most_common()) if counted else ""
