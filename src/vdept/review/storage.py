from __future__ import annotations

import json
from datetime import UTC, date, datetime

from pydantic import BaseModel, Field

from ..backends.base import BlobStore
from ..github import NewComment, PullRequest
from .change_review.risk import Risk


class PullState(BaseModel):
    round: int
    commit: str
    base_branch: str
    fingerprint: str
    same_content: list[str]
    risk: Risk


class FinishedReview(BaseModel):
    state: PullState
    summary: str = ""
    comments: list[NewComment] = Field(default_factory=list)
    fixed_threads: list[str] = Field(default_factory=list)


class FailedTries(BaseModel):
    commit: str = ""
    base_branch: str = ""
    count: int = 0
    retry_at: datetime = datetime.min.replace(tzinfo=UTC)
    problem: str = "it stopped before it finished"
    has_given_up: bool = False


class Told(BaseModel):
    commit: str
    ready: bool
    failing: list[str]
    threads: list[str]
    objections: list[str]


class Requester(BaseModel):
    job: str
    commit: str = ""
    told_about_push: str = ""
    told: Told | None = None


class Night(BaseModel):
    day: date
    last_file: str = ""


async def load_state(blobs: BlobStore, pull: PullRequest) -> PullState | None:
    return await _load(blobs, _name("state", pull.repo, pull.number), PullState)


async def save_state(blobs: BlobStore, pull: PullRequest, state: PullState) -> None:
    await _save(blobs, _name("state", pull.repo, pull.number), state)


async def load_finished_review(blobs: BlobStore, pull: PullRequest) -> FinishedReview | None:
    return await _load(blobs, _name("finished", pull.repo, pull.number), FinishedReview)


async def save_finished_review(blobs: BlobStore, pull: PullRequest, finished: FinishedReview) -> None:
    await _save(blobs, _name("finished", pull.repo, pull.number), finished)


async def load_failed_tries(blobs: BlobStore, pull: PullRequest) -> FailedTries:
    tries = await _load(blobs, _name("tries", pull.repo, pull.number), FailedTries)
    if tries and (tries.commit, tries.base_branch) == (pull.head, pull.base_branch):
        return tries
    return FailedTries(commit=pull.head, base_branch=pull.base_branch)


async def save_failed_tries(blobs: BlobStore, repo: str, number: int, tries: FailedTries) -> None:
    await _save(blobs, _name("tries", repo, number), tries)


async def load_requester(blobs: BlobStore, repo: str, number: int) -> Requester | None:
    requester = await _load(blobs, _name("requester", repo, number), Requester)
    return requester if requester and requester.job else None


async def save_requester(blobs: BlobStore, repo: str, number: int, requester: Requester) -> None:
    await _save(blobs, _name("requester", repo, number), requester)


async def load_requested_pulls(blobs: BlobStore, repo: str) -> set[int]:
    data = await blobs.get(f"review/requested/{repo}")
    return set(json.loads(data)) if data else set()


async def save_requested_pulls(blobs: BlobStore, repo: str, numbers: set[int]) -> None:
    await blobs.put(f"review/requested/{repo}", json.dumps(sorted(numbers)).encode())


async def load_night(blobs: BlobStore, repo: str) -> Night | None:
    return await _load(blobs, f"review/night/{repo}", Night)


async def save_night(blobs: BlobStore, repo: str, night: Night) -> None:
    await _save(blobs, f"review/night/{repo}", night)


async def _load[Shape: BaseModel](blobs: BlobStore, name: str, shape: type[Shape]) -> Shape | None:
    data = await blobs.get(name)
    return shape.model_validate_json(data) if data else None


async def _save(blobs: BlobStore, name: str, saved: BaseModel) -> None:
    await blobs.put(name, saved.model_dump_json().encode())


def _name(kind: str, repo: str, number: int) -> str:
    return f"review/{kind}/{repo}/{number}"
