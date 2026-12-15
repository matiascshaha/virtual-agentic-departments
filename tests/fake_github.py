from __future__ import annotations

import json
from itertools import count
from pathlib import Path

from conftest import git

from vdept.github import GitHubError, InvalidForGitHub

BOT = "acme-department"
OWNED_BY = {BOT: "COLLABORATOR", "ana": "OWNER", "luis": "COLLABORATOR"}


def who(login: str) -> dict:
    return {"login": login, "__typename": "Bot" if login.endswith("[bot]") else "User"}


def written_by(login: str) -> dict:
    return {"commit": {"author": {"user": {"login": login} if login else None}}}


class FakeGitHub:
    def __init__(self, remotes: Path):
        self.remotes = remotes
        self.pulls: dict[int, dict] = {}
        self.threads: dict[int, list[dict]] = {}
        self.opinions: dict[int, list[dict]] = {}
        self.reviews: list[dict] = []
        self.statuses: list[dict] = []
        self.issues: list[dict] = []
        self.checks: list[dict] = []
        self.commit_authors = [BOT]
        self.is_private = False
        self.settings: dict[str, bool] = {}
        self.merge_methods: list[str] = []
        self.refuses_lines = False
        self.down: set[str] = set()
        self.ids = count(1)

    async def __call__(self, *args: str, body: dict | None = None) -> str:
        words = [a for a in args if a not in ("api", "--paginate", "--slurp")]
        if words[0] == "graphql":
            fields = dict(word.split("=", 1) for word in words if "=" in word)
            answer = self.graphql(fields)
        else:
            method, path = ("GET", words[0]) if words[0] != "-X" else (words[1], words[2])
            if any(part in path for part in self.down):
                raise GitHubError("HTTP 503")
            answer = self.rest(method, path, body or {})
        return json.dumps([answer] if "--slurp" in args else answer)

    def rest(self, method: str, path: str, body: dict):
        if path == "user":
            return {"login": BOT}
        repo, _, rest = path.removeprefix("repos/acme/").partition("/")
        kind = rest.split("?")[0].split("/")
        match method, kind:
            case "GET", [""]:
                return {"private": self.is_private, **self.settings}
            case "POST", ["pulls"]:
                return self.open(repo, body["head"], body["title"], body["body"], base=body["base"])
            case "GET", ["pulls"]:
                return self.listed(dict(pair.split("=", 1) for pair in rest.partition("?")[2].split("&")))
            case "GET", ["pulls", number]:
                return self.fresh(self.pulls[int(number)])
            case "GET", ["pulls", _, "reviews"]:
                return self.reviews
            case "POST", ["pulls", number, "reviews"]:
                if body["comments"] and self.refuses_lines:
                    raise InvalidForGitHub("HTTP 422: line must be part of the diff")
                self.reviews.append(
                    {"user": {"login": BOT, "type": "User"}, "state": "COMMENTED", "submitted_at": "", "body": body["body"]}
                )
                for comment in body["comments"]:
                    self.add_thread(int(number), BOT, comment["body"], comment["path"], comment["line"])
                return {}
            case "POST", ["pulls", number, "comments"]:
                if "line" in body and self.refuses_lines:
                    raise InvalidForGitHub("HTTP 422: line must be part of the diff")
                self.add_thread(int(number), BOT, body["body"], body["path"], body.get("line"))
                return {}
            case "PUT", ["pulls", number, "merge"]:
                self.merge_methods.append(body["merge_method"])
                return self.merge(repo, self.fresh(self.pulls[int(number)]), body["sha"])
            case "POST", ["statuses", sha]:
                self.statuses.append({**body, "sha": sha})
                return {}
            case "GET", ["issues"]:
                return self.issues
            case "POST", ["issues"]:
                self.issues.append(body)
                return {}
        raise AssertionError(f"unexpected call: {method} {path}")

    def graphql(self, fields: dict) -> dict:
        every_thread = [thread for threads in self.threads.values() for thread in threads]
        thread = next((t for t in every_thread if t["id"] == fields.get("thread")), None)
        if thread and "addPullRequestReviewThreadReply" in fields["query"]:
            thread["comments"]["nodes"].append(self.comment(BOT, fields["body"], "", None))
        elif thread:
            thread["isResolved"] = True
        else:
            number = int(fields["number"])
            return {"data": {"repository": {"pullRequest": self.activity(self.fresh(self.pulls[number]))}}}
        return {}

    def activity(self, pull: dict) -> dict:
        shown = {s["context"]: s for s in self.statuses if s["sha"] == pull["head"]["sha"]}
        contexts = [{"context": s["context"], "state": s["state"].upper(), "description": s["description"]} for s in shown.values()]
        rollup = {"contexts": {"pageInfo": {"hasNextPage": False}, "nodes": [*contexts, *self.checks]}}
        commit = {"statusCheckRollup": rollup if contexts or self.checks else None}
        return {
            "latestOpinionatedReviews": {"nodes": self.opinions.get(pull["number"], [])},
            "everyCommit": {"totalCount": len(self.commit_authors), "nodes": [written_by(login) for login in self.commit_authors]},
            "commits": {"nodes": [{"commit": commit}]},
            "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": self.threads.get(pull["number"], [])},
        }

    def open(self, repo: str, branch: str, title: str = "t", text: str = "", author: str = BOT, base: str = "main") -> dict:
        number = next(self.ids)
        self.pulls[number] = {
            "number": number,
            "title": title,
            "body": text,
            "user": {"login": author, "type": "User"},
            "author_association": OWNED_BY.get(author, "NONE"),
            "base": {"ref": base, "repo": {"private": self.is_private}},
            "head": {"ref": branch, "sha": ""},
            "draft": False,
            "state": "open",
            "merged_at": None,
            "html_url": f"https://github.com/acme/{repo}/pull/{number}",
        }
        return self.fresh(self.pulls[number])

    def listed(self, asked: dict) -> list[dict]:
        branch = asked.get("head", "").partition(":")[2]
        return [
            self.fresh(pull)
            for pull in self.pulls.values()
            if asked["state"] in ("all", pull["state"])
            and branch in ("", pull["head"]["ref"])
            and asked.get("base", pull["base"]["ref"]) == pull["base"]["ref"]
        ]

    def fresh(self, pull: dict) -> dict:
        bare = self.remotes / f"{pull['html_url'].split('/')[4]}.git"
        if pull["state"] == "open":
            pull["head"]["sha"] = git(bare, "rev-parse", pull["head"]["ref"]).strip()
            git(bare, "update-ref", f"refs/pull/{pull['number']}/head", pull["head"]["sha"])
        return pull

    def merge(self, repo: str, pull: dict, sha: str) -> dict:
        assert sha == pull["head"]["sha"]
        work = self.remotes.parent / f"merge-{next(self.ids)}"
        git(self.remotes, "clone", "-q", str(self.remotes / f"{repo}.git"), str(work))
        git(work, "-c", "user.name=gh", "-c", "user.email=gh@x", "merge", "-q", "--no-ff", "-m", "merge", sha)
        git(work, "push", "-q", "origin", "main")
        pull.update(state="closed", merged_at="now")
        return {}

    def add_opinion(self, number: int, login: str, state: str, text: str = "") -> None:
        others = [opinion for opinion in self.opinions.get(number, []) if opinion["author"]["login"] != login]
        commit = {"oid": self.fresh(self.pulls[number])["head"]["sha"]}
        self.opinions[number] = [*others, {"author": who(login), "state": state, "body": text, "commit": commit}]

    def add_thread(self, number: int, author: str, text: str, path: str = "hello.txt", line: int | None = 1) -> dict:
        thread = {"id": f"T{next(self.ids)}", "isResolved": False, "comments": {"nodes": [self.comment(author, text, path, line)]}}
        self.threads.setdefault(number, []).append(thread)
        return thread

    def comment(self, author: str, text: str, path: str, line: int | None) -> dict:
        return {"author": who(author), "authorAssociation": OWNED_BY.get(author, "NONE"), "body": text, "path": path, "line": line}

    def add_check(self, name: str, conclusion: str | None, workflow: str = "CI", started: str | None = "1", event: str = "push") -> None:
        suite = {"app": {"slug": "github-actions"}, "workflowRun": {"event": event, "workflow": {"name": workflow}}}
        status = "COMPLETED" if conclusion else "IN_PROGRESS"
        self.checks.append({"name": name, "status": status, "conclusion": conclusion, "startedAt": started, "checkSuite": suite})

    def status(self, name: str) -> tuple[str, str]:
        found = [s for s in self.statuses if s["context"] == name]
        return (found[-1]["state"], found[-1]["description"]) if found else ("", "")
