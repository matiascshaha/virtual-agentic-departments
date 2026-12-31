"""Reading pull requests, and posting reviews on them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from ..github import REPLY, WRITERS, Comment, Thread
from .client import GitHub, InvalidForGitHub

PULL_URL = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
ACTIVITY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      latestOpinionatedReviews(first: 100, writersOnly: true) {
        nodes { author { login __typename } state body commit { oid } }
      }
      commits(first: 100) { totalCount nodes { commit { author { user { login } } } } }
      reviewThreads(first: 50, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved comments(first: 50) { nodes { author { login __typename } authorAssociation body path line } } }
      }
    }
  }
}"""
RESOLVE = "mutation($thread: ID!) { resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } } }"


@dataclass(frozen=True)
class PullRequest:
    repo: str
    clone_url: str
    repo_is_public: bool
    number: int
    title: str
    description: str
    author: str
    author_is_person: bool
    author_can_write: bool
    base_branch: str
    base: str
    head: str
    is_draft: bool
    url: str


@dataclass(frozen=True)
class Opinion:
    person: str
    is_person: bool
    state: str
    commit: str


@dataclass(frozen=True)
class PullActivity:
    threads: list[Thread]
    opinions: list[Opinion]
    commit_authors: set[str]  # "" stands for a commit whose email no GitHub account has


class NewComment(BaseModel):
    path: str
    line: int | None
    side: str
    text: str


async def read_repos(github: GitHub) -> list[str]:
    found = await github.every_page("installation/repositories?per_page=100", "repositories")
    return [repo["full_name"] for repo in found if not repo["archived"]]


async def read_open_pulls(github: GitHub, repo: str) -> list[PullRequest]:
    return [_pull(repo, found) for found in await github.every_page(f"repos/{repo}/pulls?state=open&per_page=100")]


async def read_pull(github: GitHub, repo: str, number: int) -> PullRequest:
    return _pull(repo, await github.get(f"repos/{repo}/pulls/{number}"))


async def read_activity(github: GitHub, pull: PullRequest, trusted: set[str]) -> PullActivity:
    """In a public repo anyone can comment, so there only people who can write, and the ``trusted`` logins, are heard."""
    owner, name = pull.repo.split("/")
    pages, after = [], None
    while True:
        answer = await github.graphql(ACTIVITY, owner=owner, name=name, number=pull.number, after=after)
        pages.append(answer["repository"]["pullRequest"])
        shown = pages[-1]["reviewThreads"]["pageInfo"]
        if not shown["hasNextPage"]:
            break
        after = shown["endCursor"]
    threads = [_thread(node, trusted if pull.repo_is_public else None) for page in pages for node in page["reviewThreads"]["nodes"]]
    return PullActivity(
        threads=[thread for thread in threads if thread],
        opinions=[_opinion(node) for node in pages[0]["latestOpinionatedReviews"]["nodes"]],
        commit_authors=_commit_authors(pages[0]["commits"]),
    )


async def reviewed_commits(github: GitHub, pull: PullRequest, login: str) -> list[str]:
    """The commits that ``login`` posted a review on, newest first."""
    found = await github.every_page(f"repos/{pull.repo}/pulls/{pull.number}/reviews?per_page=100")
    return list(dict.fromkeys(review["commit_id"] for review in reversed(found) if (review["user"] or {}).get("login") == login))


async def post_review(github: GitHub, pull: PullRequest, text: str, comments: list[NewComment]) -> None:
    on_lines = [{"path": c.path, "line": c.line, "side": c.side, "body": c.text} for c in comments if c.line is not None]
    rest = [comment for comment in comments if comment.line is None]
    review = {"commit_id": pull.head, "event": "COMMENT", "body": text}
    path = f"repos/{pull.repo}/pulls/{pull.number}/reviews"
    try:
        await github.post(path, {**review, "comments": on_lines})
    except InvalidForGitHub:
        if not on_lines:
            raise
        rest = comments
        await github.post(path, {**review, "comments": []})
    for comment in rest:
        await _post_comment(github, pull, comment)


async def reply(github: GitHub, thread_id: str, text: str) -> None:
    await github.graphql(REPLY, thread=thread_id, body=text)


async def close_thread(github: GitHub, thread_id: str) -> None:
    await github.graphql(RESOLVE, thread=thread_id)


async def _post_comment(github: GitHub, pull: PullRequest, comment: NewComment) -> None:
    path = f"repos/{pull.repo}/pulls/{pull.number}/comments"
    about = {"commit_id": pull.head, "path": comment.path, "body": comment.text}
    if comment.line is not None:
        try:
            await github.post(path, {**about, "line": comment.line, "side": comment.side})
            return
        except InvalidForGitHub:
            pass
    await github.post(path, {**about, "subject_type": "file"})


def _pull(repo: str, found: dict[str, Any]) -> PullRequest:
    author = found["user"] or {"login": "ghost", "type": ""}
    return PullRequest(
        repo=repo,
        clone_url=found["base"]["repo"]["clone_url"],
        repo_is_public=not found["base"]["repo"]["private"],
        number=found["number"],
        title=found["title"],
        description=found["body"] or "",
        author=author["login"],
        author_is_person=author["type"] == "User",
        author_can_write=found["author_association"] in WRITERS,
        base_branch=found["base"]["ref"],
        base=found["base"]["sha"],
        head=found["head"]["sha"],
        is_draft=found["draft"],
        url=found["html_url"],
    )


def _login(author: dict[str, Any] | None) -> tuple[str, bool]:
    """The name, as the rest of GitHub writes it, and whether it is a person's. GraphQL leaves the [bot] out of an app's name, and a
    person can have the name that is left."""
    if author is None:
        return "ghost", False
    return author["login"] + ("[bot]" if author["__typename"] == "Bot" else ""), author["__typename"] == "User"


def _commit_authors(commits: dict[str, Any]) -> set[str]:
    authors = {((node["commit"]["author"] or {}).get("user") or {}).get("login", "") for node in commits["nodes"]}
    return authors | {""} if commits["totalCount"] > len(commits["nodes"]) else authors


def _thread(node: dict[str, Any], trusted: set[str] | None) -> Thread | None:
    written = node["comments"]["nodes"]
    heard = [each for each in written if trusted is None or each["authorAssociation"] in WRITERS or _login(each["author"])[0] in trusted]
    if not heard or heard[0] is not written[0]:
        return None
    first = written[0]
    return Thread(
        id=node["id"],
        place=f"{first['path']}:{first['line']}" if first["line"] else first["path"],
        comments=[Comment(*_login(each["author"]), each["body"]) for each in heard],
        is_open=not node["isResolved"],
    )


def _opinion(node: dict[str, Any]) -> Opinion:
    return Opinion(*_login(node["author"]), state=node["state"], commit=(node["commit"] or {}).get("oid", ""))
