"""GitHub as the reviewer sees it: over HTTP, as a GitHub App. The pull requests and their branches are FakeGitHub's."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from aiohttp import web
from fake_github import OWNED_BY, FakeGitHub, who

from vdept.reviewer.client import NEEDS

APP = 42
ME = "vd-reviewer[bot]"
DEPARTMENT = "acme-department[bot]"  # the App that VD's other agents work as


def named(login: str) -> dict:
    """In a GraphQL answer an app's name comes without its [bot]."""
    return {"login": login.removesuffix("[bot]"), "__typename": who(login)["__typename"]}


class ReviewerGitHub(FakeGitHub):
    def __init__(self, remotes: Path):
        super().__init__(remotes)
        self.check_runs: list[dict] = []
        self.posted: list[dict] = []  # reviews by the reviewer
        self.opinions: dict[int, list[dict]] = {}
        self.commit_authors: list[str | None] = [None]
        self.granted = dict(NEEDS)
        self.down: set[str] = set()  # ends of the addresses that fail
        self.refuses_lines = False
        self.calls: Counter = Counter()
        self.tokens = 0

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self.answer)
        return app

    async def answer(self, request: web.Request) -> web.Response:
        path, body = request.match_info["path"], await request.json() if request.can_read_body else {}
        as_app = path == "app" or path.startswith("app/")
        login = request.headers.get("Authorization", "").removeprefix("Bearer ")
        assert login.startswith("ey") if as_app else login in ("", f"token-{self.tokens}"), (path, login)
        self.calls[request.method, path.split("/")[-1]] += 1
        if any(path.endswith(end) for end in self.down):
            return web.json_response({"message": "try later"}, status=502)
        found = self.route(request.method, path.split("/"), body)
        if found is None:
            return web.json_response({"message": "Validation Failed"}, status=422)
        etag = f'"{hash(json.dumps(found))}"'
        if request.method == "GET" and request.headers.get("If-None-Match") == etag:
            self.calls["not changed"] += 1
            return web.Response(status=304)
        return web.json_response(found, headers={"ETag": etag})

    def route(self, method: str, path: list[str], body: dict):
        match method, path:
            case "GET", ["app"]:
                return {"id": APP, "slug": "vd-reviewer"}
            case "GET", ["app", "installations"]:
                return [{"id": 7, "account": {"login": "acme"}, "permissions": self.granted, "suspended_at": None}]
            case "POST", ["app", "installations", "7", "access_tokens"]:
                assert body == {"permissions": NEEDS}
                self.tokens += 1
                return {"token": f"token-{self.tokens}"}
            case "GET", ["installation", "repositories"]:
                return {"repositories": [{"full_name": "acme/backend", "archived": False}, {"full_name": "acme/old", "archived": True}]}
            case "GET", ["repos", "acme", repo, "pulls"]:
                return [self.with_address(pull) for pull in self.listed(repo, {"state": "open"})]
            case "GET", ["repos", "acme", _, "pulls", number]:
                return self.with_address(self.fresh(self.pulls[int(number)]))
            case "GET", ["repos", "acme", _, "pulls", number, "reviews"]:
                return [review for review in self.posted if review["number"] == int(number)]
            case "POST", ["repos", "acme", _, "pulls", number, "reviews"]:
                if self.refuses_lines and body["comments"]:
                    return None
                assert body["event"] == "COMMENT", "it never approves"
                self.posted.append({**body, "number": int(number), "user": {"login": ME}})
                for comment in body["comments"]:
                    self.add_thread(int(number), ME, comment["body"], comment["path"], comment["line"])
                return {}
            case "POST", ["repos", "acme", _, "pulls", number, "comments"]:
                if self.refuses_lines and "line" in body:
                    return None
                self.add_thread(int(number), ME, body["body"], body["path"], body.get("line"))
                return {}
            case "GET", ["repos", "acme", _, "commits", commit, "check-runs"]:
                return {"check_runs": [run for run in self.check_runs if run["head_sha"] == commit]}
            case "POST", ["repos", "acme", _, "check-runs"]:
                run = {"id": next(self.ids), "app": {"id": APP}, "conclusion": None, **body}
                self.check_runs.append(run)
                return run
            case "PATCH", ["repos", "acme", _, "check-runs", number]:
                run = next(run for run in self.check_runs if run["id"] == int(number))
                assert run["app"]["id"] == APP
                run |= body
                return run
            case "POST", ["graphql"]:
                return {"data": self.query(body["query"], body["variables"])}
        raise AssertionError(f"unexpected call: {method} {'/'.join(path)}")

    def query(self, query: str, given: dict) -> dict:
        if "thread" in given:
            [thread] = [t for threads in self.threads.values() for t in threads if t["id"] == given["thread"]]
            assert "addPullRequestReviewThreadReply" in query, "GitHub refuses to resolve a thread for an App that cannot change code"
            thread["comments"]["nodes"].append(self.comment(ME, given["body"], "", None))
            return {}
        number = given["number"]
        shown = []
        for thread in self.threads.get(number, []):
            comments = [{**node, "author": named(node["author"]["login"])} for node in thread["comments"]["nodes"]]
            shown.append({**thread, "comments": {"nodes": comments}})
        authors = [{"commit": {"author": {"user": {"login": login} if login else None}}} for login in self.commit_authors]
        pull = {
            "latestOpinionatedReviews": {"nodes": self.opinions.get(number, [])},
            "commits": {"totalCount": len(authors), "nodes": authors},
            "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": shown},
        }
        return {"repository": {"pullRequest": pull}}

    def with_address(self, pull: dict) -> dict:
        author = {"login": pull["user"]["login"], "type": who(pull["user"]["login"])["__typename"]}
        return {
            **pull,
            "user": author,
            "base": {**pull["base"], "sha": "", "repo": {**pull["base"]["repo"], "clone_url": str(self.bare(pull))}},
        }

    def comment(self, author: str, text: str, path: str, line: int | None) -> dict:
        return {"author": who(author), "authorAssociation": OWNED_BY.get(author, "NONE"), "body": text, "path": path, "line": line}

    def add_opinion(self, number: int, person: str, state: str) -> None:
        """What a person says now about the newest commit; it replaces what they said before."""
        before = [opinion for opinion in self.opinions.get(number, []) if opinion["author"]["login"] != person]
        commit = self.fresh(self.pulls[number])["head"]["sha"]
        self.opinions[number] = [*before, {"author": named(person), "state": state, "body": "", "commit": {"oid": commit}}]

    def shown(self, name: str, number: int = 1) -> tuple[str, str] | None:
        """The newest check of this name on the pull request's newest commit."""
        commit = self.fresh(self.pulls[number])["head"]["sha"]
        runs = [run for run in self.check_runs if (run["name"], run["head_sha"]) == (name, commit)]
        return (runs[-1]["conclusion"] if runs[-1]["status"] == "completed" else "pending", runs[-1]["output"]["title"]) if runs else None
