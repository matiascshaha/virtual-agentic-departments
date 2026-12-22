from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

GITHUB_URL = re.compile(r"^(?:(?:https?|ssh)://)?(?:[^@/]+@)?(?:www\.)?github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
TIMEOUT_SECONDS = 120
WRITERS = {"OWNER", "MEMBER", "COLLABORATOR"}
PASSING = {"SUCCESS", "NEUTRAL", "SKIPPED"}
WAITING = {"PENDING", "EXPECTED"}
ACTIVITY = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    isPrivate
    pullRequest(number: $number) {
      state isDraft headRefOid mergeable
      comments(last: 50) { nodes { id author { login __typename } authorAssociation body } }
      reviews(last: 50) { nodes { id author { login __typename } authorAssociation body state } }
      commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) {
        pageInfo { hasNextPage }
        nodes {
          ... on CheckRun { name status conclusion startedAt checkSuite { app { slug } workflowRun { event workflow { name } } } }
          ... on StatusContext { context state }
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
FROM_US = "<!-- written by an agent of the department -->"  # agents may use a person's account, so its name does not tell


class GitHubError(Exception):
    pass


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    head: str  # the commit it is at
    is_open: bool
    is_draft: bool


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
class Remark:
    """What someone wrote about the whole pull request: a comment, or a review that asks for something."""

    id: str
    author: str
    is_person: bool
    text: str
    asks_for_changes: bool


@dataclass(frozen=True)
class PullActivity:
    status: Literal["open", "merged", "closed"]
    is_draft: bool
    head: str
    threads: list[Thread]
    remarks: list[Remark]
    has_conflict: bool
    failing: list[str]
    running: list[str]
    passing: list[str]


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
        raise GitHubError(f"gh {' '.join(args[:3])} failed: {problem}")
    return out.decode(errors="replace")


async def find_pulls(repo: str, branch: str, base: str) -> list[PullRequest]:
    owner = repo.split("/")[0]
    return [_pull(found) for found in await _every_page(f"repos/{repo}/pulls?state=all&base={base}&head={owner}:{branch}")]


async def open_pull(repo: str, branch: str, base: str, title: str, description: str) -> PullRequest:
    asked = {"title": title, "head": branch, "base": base, "body": description}
    return _pull(json.loads(await gh("api", "-X", "POST", f"repos/{repo}/pulls", body=asked)))


async def read_activity(repo: str, number: int) -> PullActivity:
    owner, name = repo.split("/")
    variables = ["-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}"]
    answers = _pages(await gh("api", "graphql", "--paginate", "-f", f"query={ACTIVITY}", *variables))
    pages = [answer["data"]["repository"]["pullRequest"] for answer in answers]
    is_public = not answers[0]["data"]["repository"]["isPrivate"]
    commit = pages[0]["commits"]["nodes"][0]["commit"]
    contexts = (commit["statusCheckRollup"] or {}).get("contexts") or {"nodes": [], "pageInfo": {"hasNextPage": False}}
    checks = _checks(contexts["nodes"])
    unread = ["more than 100 checks"] if contexts["pageInfo"]["hasNextPage"] else []
    threads = [_thread(node, is_public) for page in pages for node in page["reviewThreads"]["nodes"]]
    return PullActivity(
        status=pages[0]["state"].lower(),
        is_draft=pages[0]["isDraft"],
        head=pages[0]["headRefOid"],
        threads=[thread for thread in threads if thread],
        remarks=_remarks(pages[0], is_public),
        has_conflict=pages[0]["mergeable"] == "CONFLICTING",
        failing=sorted(name for name, state in checks.items() if state not in PASSING | WAITING),
        running=sorted(name for name, state in checks.items() if state in WAITING) + unread,
        passing=sorted(name for name, state in checks.items() if state in PASSING),
    )


async def reply_in_thread(thread_id: str, text: str) -> None:
    await gh("api", "graphql", "-f", f"query={REPLY}", "-f", f"thread={thread_id}", "-f", f"body={text}\n\n{FROM_US}")


async def comment(repo: str, number: int, text: str) -> None:
    await gh("api", "-X", "POST", f"repos/{repo}/issues/{number}/comments", body={"body": f"{text}\n\n{FROM_US}"})


async def set_draft(repo: str, number: int, is_draft: bool) -> None:
    await gh("pr", "ready", str(number), "--repo", repo, *(["--undo"] if is_draft else []))


async def _every_page(path: str) -> list[dict[str, Any]]:
    return [found for page in _pages(await gh("api", "--paginate", path)) for found in page]


def _pages(output: str) -> list[Any]:
    """gh writes one JSON document after another. Its --slurp would join them, but Debian's gh, in our images, is too old for it."""
    pages, decoder, rest = [], json.JSONDecoder(), output.strip()
    while rest:
        page, end = decoder.raw_decode(rest)
        pages.append(page)
        rest = rest[end:].lstrip()
    return pages


def _pull(found: dict[str, Any]) -> PullRequest:
    return PullRequest(found["number"], found["html_url"], found["head"]["sha"], found["state"] == "open", found["draft"])


def _thread(node: dict[str, Any], is_public: bool) -> Thread | None:
    written = node["comments"]["nodes"]
    trusted = [comment for comment in written if not is_public or _is_trusted(comment)]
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


def _is_trusted(node: dict[str, Any]) -> bool:
    """On a public repo anyone can comment. A bot can only review where the owner installed it."""
    return node["authorAssociation"] in WRITERS or (node["author"] or {}).get("__typename") == "Bot"


def _remarks(pull: dict[str, Any], is_public: bool) -> list[Remark]:
    found = [node for node in pull["comments"]["nodes"] if (node["author"] or {}).get("__typename") != "Bot"]  # they only report
    found += [
        node for node in pull["reviews"]["nodes"] if node["state"] == "CHANGES_REQUESTED" or node["state"] == "COMMENTED" and node["body"]
    ]
    heard = [(node, _comment(node)) for node in found if not is_public or _is_trusted(node)]
    return [
        Remark(node["id"], comment.author, comment.is_person, comment.text, node.get("state") == "CHANGES_REQUESTED")
        for node, comment in heard
        if FROM_US not in comment.text
    ]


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
