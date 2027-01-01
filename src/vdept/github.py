from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import groupby
from typing import Any, Literal
from urllib.parse import urlencode

from .department.config import FoundRepo
from .github_app import TOKEN_FILE, new_repo

GITHUB_URL = re.compile(r"^(?:(?:https?|ssh)://)?(?:[^@/]+@)?(?:www\.)?github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
TIMEOUT_SECONDS = 120
WRITERS = {"OWNER", "MEMBER", "COLLABORATOR"}
UNREAD = "more than 100 checks"  # stands for those that were not read
PASSING = {"SUCCESS", "NEUTRAL", "SKIPPED"}
WAITING = {"PENDING", "EXPECTED"}
ACTIVITY = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    isPrivate
    pullRequest(number: $number) {
      state isDraft headRefOid baseRefName mergeable
      comments(last: 50) { nodes { id author { login __typename } authorAssociation body } }
      reviews(last: 50) { nodes { id author { login __typename } authorAssociation body state } }
      commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) {
        pageInfo { hasNextPage }
        nodes {
          ... on CheckRun { name title status conclusion startedAt checkSuite { app { slug databaseId } workflowRun { event workflow { name } } } }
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
FROM_REVIEWER = "<!-- written by the reviewer -->"  # in its summary, and in the comment that starts each finding's thread
MAIN_DAYS = 7  # how far back the checks on a main branch are read
MAIN_RUNS = 10  # how many runs of one workflow, at most
FROM_US = "<!-- written by an agent of the department -->"  # agents may use a person's account, so its name does not tell
FIXED = "Fixed in "  # how the reviewer's answer under its own comment starts


class GitHubError(Exception):
    @property
    def is_refusal(self) -> bool:
        """GitHub understood what was asked and says no, and trying again as it is does not help."""
        return bool(re.search(r"\(HTTP 4(03|05|22)\)", str(self)))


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
    def is_unanswered(self) -> bool:
        """No agent of the department wrote the last word in it."""
        return self.is_open and FROM_US not in self.comments[-1].text

    @property
    def is_finding(self) -> bool:
        """The department's reviewer started it, and nobody answered."""
        first, last = self.comments[0], self.comments[-1]
        return self.is_unanswered and not first.is_person and FROM_REVIEWER in first.text and not last.is_person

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
class Verdict:
    """What one of the reviewer's two checks says (R40)."""

    state: Literal["pending", "success", "failure"]
    title: str


@dataclass(frozen=True)
class PullActivity:
    status: Literal["open", "merged", "closed"]
    is_draft: bool
    head: str
    base: str
    threads: list[Thread]
    remarks: list[Remark]
    has_conflict: bool
    failing: list[str]
    running: list[str]
    passing: list[str]
    verdicts: dict[str, Verdict]  # the reviewer's checks, which are not in the three lists
    approvals: list[tuple[str, str]] = field(default_factory=list)  # the review's id and who approved


@dataclass(frozen=True)
class JobResult:
    """What one run on a main branch says about a job of its workflow."""

    workflow_id: int
    workflow: str
    job: str | None  # None: every job of the workflow. Empty: the workflow file itself
    run_id: int
    commit: str
    url: str
    passed: bool


@dataclass(frozen=True)
class MainChecks:
    results: list[JobResult]  # newest first
    unfinished: set[int]  # workflows whose newest run has not ended
    run_ids: set[int]  # every run of the last MAIN_DAYS, also those that say nothing

    @property
    def failing(self) -> list[JobResult]:
        """The jobs for which the newest run that says something about them says they failed."""
        judged: set[tuple[int, str | None]] = set()
        failing = []
        for result in self.results:
            if (result.workflow_id, result.job) in judged or (result.workflow_id, None) in judged:
                continue
            judged.add((result.workflow_id, result.job))
            if not result.passed and result.workflow_id not in self.unfinished:
                failing.append(result)
        return failing

    def passed_since(self, workflow_id: int, job: str, run_id: int) -> bool:
        """Whether a job that failed passed later, or in the same run when somebody started that again. One that is too old to
        be in the list counts as passed."""
        later = [result for result in self.results if result.workflow_id == workflow_id and result.run_id >= run_id]
        return run_id not in self.run_ids or any(result.passed and result.job in (None, job) for result in later)


def github_name(url: str) -> str | None:
    found = GITHUB_URL.match(url)
    return found[1] if found else None


def is_in(org: str, repo: str) -> bool:
    return repo.partition("/")[0].lower() == org.lower()


def one_line(text: str) -> str:
    """Text from GitHub that others wrote, without line breaks or anything else that could make it look like more than a name."""
    return "".join(character for character in " ".join(text.split()) if character.isprintable())[:100]


async def gh(*args: str, body: dict[str, Any] | None = None) -> str:
    command = ["gh", *args, *(["--input", "-"] if body is not None else [])]
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except FileNotFoundError as e:
        raise GitHubError("the gh command is not installed") from e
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


async def org_repos(org: str) -> list[FoundRepo]:
    """The organization's repos that VD can work in now (R52). A GitHub App has a list of its own, because the organization's
    would also hold public repos that the App is not installed on."""
    if os.environ.get(TOKEN_FILE):
        pages = [page["repositories"] for page in _pages(await gh("api", "--paginate", "installation/repositories?per_page=100"))]
    else:
        pages = _pages(await gh("api", "--paginate", f"orgs/{org}/repos?per_page=100"))
        # What a person's login can only read is of no use.
        pages = [[repo for repo in page if repo.get("permissions", {}).get("push", True)] for page in pages]
    return [
        FoundRepo(
            name=repo["name"],
            url=f"github.com/{repo['full_name']}",
            branch=repo["default_branch"],
            description=one_line(repo["description"] or ""),
            is_private=repo["private"],
            pushed_at=repo["pushed_at"] or "",
        )
        for page in pages
        for repo in page
        if is_in(org, repo["full_name"]) and not repo["archived"] and not repo["disabled"]
    ]


async def create_repo(org: str, name: str, description: str) -> None:
    """With the login that gh has here. Where agents work as a GitHub App, `vd github-token` does it instead (github_app.py)."""
    await gh("api", "-X", "POST", f"orgs/{org}/repos", body=new_repo(name, description))


async def find_pulls(repo: str, branch: str, base: str) -> list[PullRequest]:
    owner = repo.split("/")[0]
    return [_pull(found) for found in await _every_page(f"repos/{repo}/pulls?state=all&base={base}&head={owner}:{branch}")]


async def open_pull(repo: str, branch: str, base: str, title: str, description: str) -> PullRequest:
    asked = {"title": title, "head": branch, "base": base, "body": description}
    return _pull(json.loads(await gh("api", "-X", "POST", f"repos/{repo}/pulls", body=asked)))


async def merge_pull(repo: str, number: int, commit: str) -> None:
    """Only while it is still at this commit: GitHub refuses it otherwise."""
    await gh("api", "-X", "PUT", f"repos/{repo}/pulls/{number}/merge", body={"sha": commit, "merge_method": "merge"})


async def read_activity(repo: str, number: int, reviewer_app: int | None = None) -> PullActivity:
    owner, name = repo.split("/")
    variables = ["-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}"]
    answers = _pages(await gh("api", "graphql", "--paginate", "-f", f"query={ACTIVITY}", *variables))
    pages = [answer["data"]["repository"]["pullRequest"] for answer in answers]
    is_public = not answers[0]["data"]["repository"]["isPrivate"]
    commit = pages[0]["commits"]["nodes"][0]["commit"]
    contexts = (commit["statusCheckRollup"] or {}).get("contexts") or {"nodes": [], "pageInfo": {"hasNextPage": False}}
    from_reviewer = [node for node in contexts["nodes"] if reviewer_app and _app_id(node) == reviewer_app]
    checks = _checks([node for node in contexts["nodes"] if node not in from_reviewer])
    unread = [UNREAD] if contexts["pageInfo"]["hasNextPage"] else []
    threads = [_thread(node, is_public) for page in pages for node in page["reviewThreads"]["nodes"]]
    return PullActivity(
        status=pages[0]["state"].lower(),
        is_draft=pages[0]["isDraft"],
        head=pages[0]["headRefOid"],
        base=pages[0]["baseRefName"],
        threads=[thread for thread in threads if thread],
        remarks=_remarks(pages[0], is_public),
        has_conflict=pages[0]["mergeable"] == "CONFLICTING",
        failing=sorted(name for name, state in checks.items() if state not in PASSING | WAITING),
        running=sorted(name for name, state in checks.items() if state in WAITING) + unread,
        passing=sorted(name for name, state in checks.items() if state in PASSING),
        verdicts=_verdicts(from_reviewer),
        approvals=[
            (node["id"], _comment(node).author)
            for node in pages[0]["reviews"]["nodes"]
            if node["state"] == "APPROVED" and (not is_public or _is_trusted(node))
        ],
    )


async def read_main(repo: str, branch: str) -> MainChecks:
    """How the GitHub Actions jobs that run on each push to a repo's main branch are doing (R63).

    It goes by jobs, not by runs: GitHub also calls a run failed when it had no machine for one of its jobs, and such a run says
    nothing about that job.
    """
    since = f"{datetime.now(UTC) - timedelta(days=MAIN_DAYS):%Y-%m-%d}"
    asked = urlencode({"branch": branch, "event": "push", "created": f">={since}", "exclude_pull_requests": "true", "per_page": 100})
    pages = _pages(await gh("api", "--paginate", f"repos/{repo}/actions/runs?{asked}"))
    runs = {run["id"]: run for page in pages for run in page["workflow_runs"]}  # a run can be on two pages when one starts in between
    newest_first = sorted(runs.values(), key=lambda run: (run["workflow_id"], -run["id"]))
    results, unfinished = [], set()
    for workflow_id, group in groupby(newest_first, key=lambda run: run["workflow_id"]):
        for position, run in enumerate(list(group)[:MAIN_RUNS]):
            if run["status"] != "completed":
                if position == 0:
                    unfinished.add(workflow_id)
                continue
            results += await _job_results(repo, run)
            if run["conclusion"] == "success":
                break
    return MainChecks(results, unfinished, set(runs))


async def _job_results(repo: str, run: dict[str, Any]) -> list[JobResult]:
    def result(job: str | None, passed: bool, url: str = run["html_url"]) -> JobResult:
        return JobResult(run["workflow_id"], run["name"] or run["path"], job, run["id"], run["head_sha"], url, passed)

    if run["conclusion"] == "success":
        return [result(None, True)]
    if run["conclusion"] not in ("failure", "timed_out", "startup_failure"):
        return []  # such as cancelled: it says nothing
    pages = _pages(await gh("api", "--paginate", f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100"))
    jobs = [job for page in pages for job in page["jobs"]]
    if not jobs:
        return [result("", False)]
    ran = [job for job in jobs if job["steps"] and job["conclusion"] in ("success", "failure", "timed_out")]  # no steps: it never started
    ran.sort(key=lambda job: job["conclusion"] == "success")  # two jobs can have one name, and then the first one listed counts
    return [result("", True), *(result(job["name"], job["conclusion"] == "success", job["html_url"]) for job in ran)]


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


def says_fixed(comment: Comment, first: Comment) -> bool:
    """The bot that started the thread says that its finding is fixed. As the last word it closes the thread, although GitHub goes on showing it
    as unresolved: only an App that can change code may resolve one, and the reviewer's cannot."""
    return not first.is_person and (comment.author, comment.is_person) == (first.author, False) and comment.text.startswith(FIXED)


def _thread(node: dict[str, Any], is_public: bool) -> Thread | None:
    written = node["comments"]["nodes"]
    trusted = [comment for comment in written if not is_public or _is_trusted(comment)]
    if not trusted or trusted[0] is not written[0]:
        return None
    first = written[0]
    comments = [_comment(comment) for comment in trusted]
    return Thread(
        id=node["id"],
        place=f"{first['path']}:{first['line']}" if first["line"] else first["path"],
        comments=comments,
        is_open=not node["isResolved"] and not says_fixed(comments[-1], comments[0]),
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
        and (comment.is_person or FROM_REVIEWER not in comment.text)  # its findings come as threads, so its summary is no news
    ]


def _app_id(node: dict[str, Any]) -> int | None:
    return ((node.get("checkSuite") or {}).get("app") or {}).get("databaseId")


def _verdicts(nodes: list[dict[str, Any]]) -> dict[str, Verdict]:
    found = {}
    for node in _oldest_first(nodes):
        state = "pending" if node["status"] != "COMPLETED" else "success" if node["conclusion"] == "SUCCESS" else "failure"
        found[node["name"]] = Verdict(state, node["title"] or "")
    return found


def _oldest_first(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(nodes, key=lambda node: (node.get("startedAt") is None, node.get("startedAt")))


def _checks(nodes: list[dict[str, Any]]) -> dict[str, str]:
    states = {}
    for node in _oldest_first(nodes):
        if "context" in node:
            states[node["context"]] = node["state"]
        elif "name" in node:
            suite = node["checkSuite"] or {}
            run = suite.get("workflowRun") or {}
            group = f"{run['workflow']['name']} ({run['event']})" if run else (suite.get("app") or {}).get("slug")
            states[f"{group} / {node['name']}"] = node["conclusion"] if node["status"] == "COMPLETED" else "PENDING"
    return states
