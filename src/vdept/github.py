from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

GITHUB_URL = re.compile(r"^(?:(?:https?|ssh)://)?(?:[^@/]+@)?(?:www\.)?github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
TIMEOUT_SECONDS = 120
WRITERS = {"OWNER", "MEMBER", "COLLABORATOR"}
PASSING = {"SUCCESS", "NEUTRAL", "SKIPPED"}
WAITING = {"PENDING", "EXPECTED"}
ACTIVITY = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      latestOpinionatedReviews(first: 100, writersOnly: true) {
        nodes { author { login __typename } state body commit { oid } }
      }
      everyCommit: commits(first: 100) { totalCount nodes { commit { author { user { login } } } } }
      commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) {
        pageInfo { hasNextPage }
        nodes {
          ... on CheckRun { name status conclusion startedAt checkSuite { app { slug } workflowRun { event workflow { name } } } }
          ... on StatusContext { context state description }
        }
      } } } } }
      reviewThreads(first: 50, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved comments(first: 50) { nodes { author { login __typename } authorAssociation body path line } } }
      }
    }
  }
}"""
REPLY = (
    "mutation($thread: ID!, $body: String!) "
    "{ addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) { comment { id } } }"
)
RESOLVE = "mutation($thread: ID!) { resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } } }"


class GitHubError(Exception):
    pass


class InvalidForGitHub(GitHubError):
    pass


@dataclass(frozen=True)
class PullRequest:
    repo: str
    repo_is_public: bool
    number: int
    title: str
    description: str
    author: str
    author_is_person: bool
    author_can_write: bool
    branch: str
    base_branch: str
    head: str
    is_draft: bool
    is_open: bool
    is_merged: bool
    url: str


@dataclass(frozen=True)
class Comment:
    author: str
    is_person: bool
    text: str


@dataclass(frozen=True)
class Thread:
    id: str
    place: str
    comments: list[Comment]
    is_open: bool

    @property
    def author(self) -> str:
        return self.comments[0].author

    @property
    def conversation(self) -> str:
        return "\n".join([self.place, *(f"{comment.author}: {comment.text}" for comment in self.comments)])


@dataclass(frozen=True)
class Opinion:
    person: str
    is_person: bool
    state: str
    commit: str
    text: str


@dataclass(frozen=True)
class Status:
    state: str
    description: str


@dataclass(frozen=True)
class PullActivity:
    threads: list[Thread]
    opinions: list[Opinion]
    failing: list[str]
    running: list[str]
    statuses: dict[str, Status]
    commit_authors: set[str]


@dataclass(frozen=True)
class SubmittedReview:
    author: str
    is_person: bool
    state: str
    text: str
    at: str


class NewComment(BaseModel):
    path: str
    line: int | None
    side: str
    text: str


def github_name(url: str) -> str | None:
    found = GITHUB_URL.match(url)
    return found[1] if found else None


async def gh(*args: str, body: dict[str, Any] | None = None) -> str:
    command = ["gh", *args, *(["--input", "-"] if body is not None else [])]
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    given = json.dumps(body).encode() if body is not None else None
    try:
        out, err = await asyncio.wait_for(process.communicate(given), TIMEOUT_SECONDS)
    except TimeoutError as e:
        process.kill()
        await process.wait()
        raise GitHubError(f"gh {' '.join(args[:3])} did not answer within {TIMEOUT_SECONDS} seconds") from e
    if process.returncode:
        problem = (err or out).decode(errors="replace").strip()[-800:]
        kind = InvalidForGitHub if "HTTP 422" in problem else GitHubError
        raise kind(f"gh {' '.join(args[:3])} failed: {problem}")
    return out.decode(errors="replace")


async def my_login() -> str:
    return json.loads(await gh("api", "user"))["login"]


async def is_public(repo: str) -> bool:
    return not json.loads(await gh("api", f"repos/{repo}"))["private"]


async def read_open_pulls(repo: str) -> list[PullRequest]:
    return [_pull(repo, found) for found in await _every_page(f"repos/{repo}/pulls?state=open&per_page=100")]


async def read_merged_pulls(repo: str, last: int) -> list[PullRequest]:
    path = f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page={last}"
    return [pull for found in json.loads(await gh("api", path)) if (pull := _pull(repo, found)).is_merged]


async def read_pull(repo: str, number: int) -> PullRequest:
    return _pull(repo, json.loads(await gh("api", f"repos/{repo}/pulls/{number}")))


async def find_pulls(repo: str, branch: str, base: str) -> list[PullRequest]:
    owner = repo.split("/")[0]
    return [_pull(repo, found) for found in await _every_page(f"repos/{repo}/pulls?state=all&base={base}&head={owner}:{branch}")]


async def open_pull(repo: str, branch: str, base: str, title: str, description: str) -> PullRequest:
    asked = {"title": title, "head": branch, "base": base, "body": description}
    return _pull(repo, json.loads(await gh("api", "-X", "POST", f"repos/{repo}/pulls", body=asked)))


async def read_issues(repo: str, label: str) -> list[dict[str, Any]]:
    found = await _every_page(f"repos/{repo}/issues?labels={label}&state=all&per_page=100")
    return [issue for issue in found if "pull_request" not in issue]


async def read_issue(repo: str, number: int) -> dict[str, Any]:
    return json.loads(await gh("api", f"repos/{repo}/issues/{number}"))


async def read_pull_fields(repo: str, number: int) -> dict[str, Any]:
    return json.loads(await gh("api", f"repos/{repo}/pulls/{number}"))


async def read_history(repo: str, sha: str, count: int) -> list[dict[str, Any]]:
    return json.loads(await gh("api", f"repos/{repo}/commits?sha={sha}&per_page={count}"))


async def read_activity(pull: PullRequest) -> PullActivity:
    owner, name = pull.repo.split("/")
    variables = ["-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={pull.number}"]
    answers = json.loads(await gh("api", "graphql", "--paginate", "--slurp", "-f", f"query={ACTIVITY}", *variables))
    pages = [answer["data"]["repository"]["pullRequest"] for answer in answers]
    commit = pages[0]["commits"]["nodes"][0]["commit"]
    contexts = (commit["statusCheckRollup"] or {}).get("contexts") or {"nodes": [], "pageInfo": {"hasNextPage": False}}
    checks = _checks(contexts["nodes"])
    unread = ["more than 100 checks"] if contexts["pageInfo"]["hasNextPage"] else []
    threads = [_thread(node, pull.repo_is_public) for page in pages for node in page["reviewThreads"]["nodes"]]
    return PullActivity(
        threads=[thread for thread in threads if thread],
        opinions=[_opinion(node) for node in pages[0]["latestOpinionatedReviews"]["nodes"]],
        failing=sorted(name for name, state in checks.items() if state not in PASSING | WAITING),
        running=sorted(name for name, state in checks.items() if state in WAITING) + unread,
        statuses={node["context"]: Status(node["state"], node["description"] or "") for node in contexts["nodes"] if "context" in node},
        commit_authors=_commit_authors(pages[0]["everyCommit"]),
    )


async def read_submitted_reviews(pull: PullRequest) -> list[SubmittedReview]:
    return [
        SubmittedReview(
            author=(found["user"] or {}).get("login", ""),
            is_person=(found["user"] or {}).get("type") == "User",
            state=found["state"],
            text=found["body"] or "",
            at=found.get("submitted_at") or "",
        )
        for found in await _every_page(f"repos/{pull.repo}/pulls/{pull.number}/reviews?per_page=100")
    ]


async def set_status(pull: PullRequest, name: str, status: Status) -> None:
    body = {"state": status.state.lower(), "context": name, "description": status.description}
    await gh("api", "-X", "POST", f"repos/{pull.repo}/statuses/{pull.head}", body=body)


async def post_review(pull: PullRequest, text: str, comments: list[NewComment]) -> None:
    on_lines = [{"path": c.path, "line": c.line, "side": c.side, "body": c.text} for c in comments if c.line is not None]
    rest = [comment for comment in comments if comment.line is None]
    review = {"commit_id": pull.head, "event": "COMMENT", "body": text}
    path = f"repos/{pull.repo}/pulls/{pull.number}/reviews"
    try:
        await gh("api", "-X", "POST", path, body={**review, "comments": on_lines})
    except InvalidForGitHub:
        if not on_lines:
            raise
        rest = comments
        await gh("api", "-X", "POST", path, body={**review, "comments": []})
    for comment in rest:
        await _post_comment(pull, comment)


async def close_thread(thread_id: str, reason: str) -> None:
    await gh("api", "graphql", "-f", f"query={REPLY}", "-f", f"thread={thread_id}", "-f", f"body={reason}")
    await gh("api", "graphql", "-f", f"query={RESOLVE}", "-f", f"thread={thread_id}")


async def merge_pull(pull: PullRequest) -> None:
    repo = json.loads(await gh("api", f"repos/{pull.repo}"))
    allowed = {"merge": "allow_merge_commit", "squash": "allow_squash_merge", "rebase": "allow_rebase_merge"}
    method = next((method for method, setting in allowed.items() if repo.get(setting, True)), "merge")
    await gh("api", "-X", "PUT", f"repos/{pull.repo}/pulls/{pull.number}/merge", body={"sha": pull.head, "merge_method": method})


async def read_issue_texts(repo: str, author: str) -> list[str]:
    found = await _every_page(f"repos/{repo}/issues?state=all&creator={author}&per_page=100")
    return [issue["body"] or "" for issue in found if "pull_request" not in issue]


async def open_issue(repo: str, title: str, text: str) -> None:
    await gh("api", "-X", "POST", f"repos/{repo}/issues", body={"title": title, "body": text})


async def _post_comment(pull: PullRequest, comment: NewComment) -> None:
    path = f"repos/{pull.repo}/pulls/{pull.number}/comments"
    about = {"commit_id": pull.head, "path": comment.path, "body": comment.text}
    if comment.line is not None:
        try:
            await gh("api", "-X", "POST", path, body={**about, "line": comment.line, "side": comment.side})
            return
        except InvalidForGitHub:
            pass
    await gh("api", "-X", "POST", path, body={**about, "subject_type": "file"})


async def _every_page(path: str) -> list[dict[str, Any]]:
    return [found for page in json.loads(await gh("api", "--paginate", "--slurp", path)) for found in page]


def _pull(repo: str, found: dict[str, Any]) -> PullRequest:
    author = found["user"] or {"login": "ghost", "type": ""}
    return PullRequest(
        repo=repo,
        repo_is_public=not found["base"]["repo"]["private"],
        number=found["number"],
        title=found["title"],
        description=found["body"] or "",
        author=author["login"],
        author_is_person=author["type"] == "User",
        author_can_write=found["author_association"] in WRITERS,
        branch=found["head"]["ref"],
        base_branch=found["base"]["ref"],
        head=found["head"]["sha"],
        is_draft=found["draft"],
        is_open=found["state"] == "open",
        is_merged=bool(found["merged_at"]),
        url=found["html_url"],
    )


def _commit_authors(commits: dict[str, Any]) -> set[str]:
    authors = {((node["commit"]["author"] or {}).get("user") or {}).get("login", "") for node in commits["nodes"]}
    return authors | {""} if commits["totalCount"] > len(commits["nodes"]) else authors


def _thread(node: dict[str, Any], is_public: bool) -> Thread | None:
    written = node["comments"]["nodes"]
    trusted = [comment for comment in written if not is_public or comment["authorAssociation"] in WRITERS]
    if not trusted or trusted[0] is not written[0]:
        return None
    first = written[0]
    return Thread(
        id=node["id"],
        place=f"{first['path']}:{first['line']}" if first["line"] else first["path"],
        comments=[_comment(comment) for comment in trusted],
        is_open=not node["isResolved"],
    )


def _comment(node: dict[str, Any]) -> Comment:
    author = node["author"] or {"login": "ghost", "__typename": ""}
    return Comment(author["login"], author["__typename"] == "User", node["body"])


def _opinion(node: dict[str, Any]) -> Opinion:
    author = node["author"] or {"login": "ghost", "__typename": ""}
    return Opinion(
        person=author["login"],
        is_person=author["__typename"] == "User",
        state=node["state"],
        commit=(node["commit"] or {}).get("oid", ""),
        text=node["body"] or "",
    )


def _checks(nodes: list[dict[str, Any]]) -> dict[str, str]:
    states = {}
    for node in sorted(nodes, key=lambda node: (node.get("startedAt") is None, node.get("startedAt"))):
        if "context" in node:
            states[node["context"]] = node["state"]
        elif "name" in node:
            suite = node["checkSuite"] or {}
            run = suite.get("workflowRun") or {}
            group = f"{run['workflow']['name']} ({run['event']})" if run else (suite.get("app") or {}).get("slug")
            states[f"{group} / {node['name']}"] = node["conclusion"] if node["status"] == "COMPLETED" else "PENDING"
    return states
