from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

from conftest import git, make_bare_repo

from vdept.git import HOOK_VARIABLES
from vdept.github import GitHubError

BOT = "acme-department"
REVIEWER_APP = 77
OWNED_BY = {BOT: "COLLABORATOR", "ana": "OWNER", "luis": "COLLABORATOR"}


def who(login: str) -> dict:
    return {"login": login, "__typename": "Bot" if login.endswith("[bot]") else "User"}


class FakeGitHub:
    def __init__(self, remotes: Path):
        self.remotes = remotes
        self.pulls: dict[int, dict] = {}
        self.threads: dict[int, list[dict]] = {}
        self.comments: dict[int, list[dict]] = {}
        self.reviews: dict[int, list[dict]] = {}
        self.checks: list[dict] = []
        self.runs: list[dict] = []  # on main, with their jobs
        self.asked: list[str] = []
        self.repos: dict[str, dict] = {}  # of an organization, as its list has them
        self.renamed: set[str] = set()  # old names, which GitHub still follows
        self.is_private = self.is_down = False
        self.merge_tries: list[int] = []  # by VD
        self.refuses = ""  # what GitHub says when VD merges
        self.ids = count(1)

    async def __call__(self, *args: str, body: dict | None = None) -> str:
        if self.is_down:
            raise GitHubError("GitHub does not answer")
        if args[:2] == ("pr", "ready"):
            self.pulls[int(args[2])]["draft"] = "--undo" in args
            return ""
        words = [a for a in args if a not in ("api", "--paginate")]
        if words[0] == "graphql":
            fields = dict(word.split("=", 1) for word in words if "=" in word)
            answer = self.graphql(fields)
        else:
            method, path = ("GET", words[0]) if words[0] != "-X" else (words[1], words[2])
            answer = self.rest(method, path, body or {})
        return json.dumps(answer)

    def rest(self, method: str, path: str, body: dict):
        if (method, path) == ("POST", "orgs/acme/repos"):
            self.create_repo(body)
            return {}
        if path.startswith("orgs/acme/repos?"):
            return list(self.repos.values())
        if path.startswith("installation/repositories?"):  # an App's own list says that it may push nowhere
            repos = [repo | {"permissions": {"push": False}} for repo in self.repos.values()]
            return {"total_count": len(repos), "repositories": repos}
        repo, _, rest = path.removeprefix("repos/acme/").partition("/")
        kind = rest.split("?")[0].split("/")
        match method, kind:
            case "POST", ["pulls"]:
                return self.open(repo, body["head"], body["title"], body["body"], base=body["base"])
            case "GET", ["pulls"]:
                return self.listed(repo, dict(pair.split("=", 1) for pair in rest.partition("?")[2].split("&")))
            case "GET", ["actions", "runs"]:
                self.asked.append(path)
                return {"workflow_runs": [run for run in reversed(self.runs) if run["repo"] == repo]}
            case "GET", ["actions", "runs", run_id, "jobs"]:
                return {"jobs": next(run["jobs"] for run in self.runs if run["id"] == int(run_id))}
            case "PUT", ["pulls", number, "merge"]:
                return self.asked_to_merge(int(number), body)
            case "POST", ["issues", number, "comments"]:
                return self.say(int(number), BOT, body["body"])
        raise AssertionError(f"unexpected call: {method} {path}")

    def graphql(self, fields: dict) -> dict:
        every_thread = [thread for threads in self.threads.values() for thread in threads]
        thread = next((t for t in every_thread if t["id"] == fields.get("thread")), None)
        if thread and "addPullRequestReviewThreadReply" in fields["query"]:
            thread["comments"]["nodes"].append(self.comment(BOT, fields["body"], "", None))
        else:
            pull, repo = self.pulls[int(fields["number"])], fields["name"]
            if self.repos and repo not in self.repos and repo not in self.renamed:
                raise GitHubError(f"gh: Could not resolve to a Repository with the name 'acme/{repo}'.")
            return {"data": {"repository": {"isPrivate": self.is_private, "pullRequest": self.activity(self.fresh(pull))}}}
        return {}

    def activity(self, pull: dict) -> dict:
        rollup = {"contexts": {"pageInfo": {"hasNextPage": False}, "nodes": self.checks}}
        commit = {"statusCheckRollup": rollup if self.checks else None}
        return {
            "state": "MERGED" if pull["merged_at"] else pull["state"].upper(),
            "isDraft": pull["draft"],
            "headRefOid": pull["head"]["sha"],
            "baseRefName": pull["base"]["ref"],
            "mergeable": "CONFLICTING" if pull["state"] == "open" and self.merged_tree(pull) is None else "MERGEABLE",
            "comments": {"nodes": self.comments.get(pull["number"], [])},
            "reviews": {"nodes": self.reviews.get(pull["number"], [])},
            "commits": {"nodes": [{"commit": commit}]},
            "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": self.threads.get(pull["number"], [])},
        }

    def add_repo(self, name: str, owner: str = "acme", description: str | None = None, **more) -> None:
        """One that the organization's list has. Its files are in remotes/."""
        self.repos[name] = {
            "name": name,
            "full_name": f"{owner}/{name}",
            "default_branch": "main",
            "description": description,
            "private": True,
            "archived": False,
            "disabled": False,
            "pushed_at": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
            "permissions": {"push": True},
        } | more

    def create_repo(self, body: dict) -> None:
        if body["name"] in self.repos:
            raise GitHubError("name already exists on this account")
        assert body["auto_init"]
        make_bare_repo(self.remotes.parent, body["name"], {"README.md": f"# {body['name']}\n"})
        self.add_repo(body["name"], description=body["description"], private=body["private"])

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

    def listed(self, repo: str, asked: dict) -> list[dict]:
        branch = asked.get("head", "").partition(":")[2]
        return [
            self.fresh(pull)
            for pull in self.pulls.values()
            if self.bare(pull).stem == repo
            and asked["state"] in ("all", pull["state"])
            and branch in ("", pull["head"]["ref"])
            and asked.get("base", pull["base"]["ref"]) == pull["base"]["ref"]
        ]

    def fresh(self, pull: dict) -> dict:
        bare = self.bare(pull)
        if pull["state"] == "open":
            pull["head"]["sha"] = git(bare, "rev-parse", pull["head"]["ref"]).strip()
            git(bare, "update-ref", f"refs/pull/{pull['number']}/head", pull["head"]["sha"])
        return pull

    def bare(self, pull: dict) -> Path:
        return self.remotes / f"{pull['html_url'].split('/')[4]}.git"

    def merged_tree(self, pull: dict) -> str | None:
        """None when it conflicts."""
        env = {name: value for name, value in os.environ.items() if name not in HOOK_VARIABLES}
        command = ["git", "merge-tree", "--write-tree", pull["base"]["ref"], pull["head"]["ref"]]
        done = subprocess.run(command, cwd=self.bare(pull), capture_output=True, text=True, env=env)
        return done.stdout.split()[0] if done.returncode == 0 else None

    def merge(self, number: int, squash: bool = False) -> None:
        """What the person does on GitHub, until there is a bot that does it."""
        pull = self.fresh(self.pulls[number])
        assert pull["state"] == "open" and not pull["draft"], pull
        bare, base, tree = self.bare(pull), pull["base"]["ref"], self.merged_tree(pull)
        assert tree, "it conflicts"
        parents = ["-p", base] + ([] if squash else ["-p", pull["head"]["ref"]])
        who_merges = ["-c", "user.name=ana", "-c", "user.email=ana@x"]
        commit = git(bare, *who_merges, "commit-tree", tree, *parents, "-m", f"Merge #{number}").strip()
        git(bare, "update-ref", f"refs/heads/{base}", commit)
        pull |= {"state": "closed", "merged_at": "now"}

    def asked_to_merge(self, number: int, body: dict) -> dict:
        self.merge_tries.append(number)
        if self.refuses:
            raise GitHubError(self.refuses)
        if self.fresh(self.pulls[number])["head"]["sha"] != body["sha"]:
            raise GitHubError("gh: Head branch was modified. Review and try the merge again. (HTTP 409)")
        self.merge(number)
        return {"merged": True}

    def close(self, number: int) -> None:
        self.pulls[number]["state"] = "closed"

    def say(self, number: int, login: str, text: str) -> dict:
        said = {"id": f"C{next(self.ids)}", **self.comment(login, text, "", None)}
        self.comments.setdefault(number, []).append(said)
        return said

    def review(self, number: int, login: str, state: str, text: str = "") -> None:
        self.reviews.setdefault(number, []).append({"id": f"R{next(self.ids)}", **self.comment(login, text, "", None), "state": state})

    def add_thread(self, number: int, author: str, text: str, path: str = "hello.txt", line: int | None = 1) -> dict:
        thread = {"id": f"T{next(self.ids)}", "isResolved": False, "comments": {"nodes": [self.comment(author, text, path, line)]}}
        self.threads.setdefault(number, []).append(thread)
        return thread

    def comment(self, author: str, text: str, path: str, line: int | None) -> dict:
        return {"author": who(author), "authorAssociation": OWNED_BY.get(author, "NONE"), "body": text, "path": path, "line": line}

    def reviewer_says(self, review: tuple[str | None, str] | None, approval: tuple[str | None, str] = (None, "")) -> None:
        """The checks of the department's reviewer on the newest commit: a conclusion, or None while it runs, and the title."""
        self.checks = [check for check in self.checks if not check["name"].startswith("vd/")]
        suite = {"app": {"slug": "acme-reviewer", "databaseId": REVIEWER_APP}, "workflowRun": None}
        for name, (conclusion, title) in {"vd/review": review, "vd/approval": approval}.items() if review else ():
            status = "COMPLETED" if conclusion else "IN_PROGRESS"
            self.checks.append(
                {"name": name, "title": title, "status": status, "conclusion": conclusion, "startedAt": "1", "checkSuite": suite}
            )

    def add_run(self, conclusion: str | None, workflow: str = "CI", repo: str = "backend", twice: str = "", **jobs: str) -> dict:
        """A run on main. A job is its conclusion, or "no machine" for one that never started. Without a conclusion the run goes on."""
        run_id = next(self.ids)
        url = f"https://github.com/acme/{repo}/actions/runs/{run_id}"
        run = {
            "repo": repo,
            "id": run_id,
            "workflow_id": sum(map(ord, workflow)),
            "name": workflow,
            "path": ".github/workflows/x.yml",
            "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion,
            "head_sha": f"{run_id:040x}",
            "html_url": url,
            "jobs": [
                {
                    "name": name,
                    "conclusion": "cancelled" if ended == "no machine" else ended,
                    "steps": [] if ended == "no machine" else [{"name": "Run tests"}],
                    "html_url": f"{url}/job/{number}",
                }
                for number, (name, ended) in enumerate([*jobs.items(), *([(next(iter(jobs)), twice)] if twice else [])])
            ],
        }
        self.runs.append(run)
        return run

    def add_check(self, name: str, conclusion: str | None, workflow: str = "CI", started: str | None = "1", event: str = "push") -> None:
        suite = {"app": {"slug": "github-actions"}, "workflowRun": {"event": event, "workflow": {"name": workflow}}}
        status = "COMPLETED" if conclusion else "IN_PROGRESS"
        self.checks.append({"name": name, "status": status, "conclusion": conclusion, "startedAt": started, "checkSuite": suite})
