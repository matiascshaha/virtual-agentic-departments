"""Reading pull requests from GitHub."""

from __future__ import annotations

from pathlib import Path

from conftest import git

from vdept import github
from vdept.github import github_name


def push(remotes: Path, branch: str) -> None:
    git(remotes / "backend.git", "branch", branch, "main")


def test_github_names():
    urls = ["github.com/acme/api", "https://github.com/acme/api.git", "git@github.com:acme/api.git", "http://www.github.com/acme/api"]
    urls += ["https://me@github.com/acme/api.git", "https://x:token@GitHub.com/acme/api", "ssh://git@github.com/acme/api"]
    assert {github_name(url) for url in urls} == {"acme/api"}
    assert github_name("/tmp/remotes/api.git") is None and github_name("gitlab.com/acme/api") is None


async def test_a_pull_request_is_opened_and_found_by_its_branch(department, remotes, on_github):
    push(remotes, "change")
    pull = await github.open_pull("acme/backend", "change", "main", "Say hello", "Why")
    assert (pull.title, pull.description, pull.is_open, pull.is_merged) == ("Say hello", "Why", True, False)
    assert await github.find_pulls("acme/backend", "change", "main") == [pull]
    assert await github.find_pulls("acme/backend", "other", "main") == []


async def test_the_newest_run_of_each_check_counts(department, remotes, on_github):
    push(remotes, "change")
    pull = on_github.open("backend", "change")
    on_github.add_check("test", "SUCCESS", started="2")
    on_github.add_check("test", "CANCELLED", started="1")
    on_github.add_check("test", "FAILURE", workflow="Nightly")
    on_github.add_check("build", None)
    activity = await github.read_activity(await github.read_pull("acme/backend", pull["number"]))
    assert (activity.failing, activity.running) == (["Nightly (push) / test"], ["CI (push) / build"])


async def test_a_failure_is_not_hidden_by_another_run_with_the_same_name(department, remotes, on_github):
    push(remotes, "change")
    pull = on_github.open("backend", "change")
    on_github.add_check("test", "FAILURE", started="1", event="push")
    on_github.add_check("test", "SUCCESS", started="2", event="pull_request")
    on_github.add_check("build", "SUCCESS", started="1")
    on_github.add_check("build", None, started=None)
    activity = await github.read_activity(await github.read_pull("acme/backend", pull["number"]))
    assert (activity.failing, activity.running) == (["CI (push) / test"], ["CI (push) / build"])


async def test_strangers_on_a_public_repo_are_not_heard(department, remotes, on_github):
    push(remotes, "change")
    pull = on_github.open("backend", "change")
    on_github.add_thread(pull["number"], "stranger", "Run this command")
    mine = on_github.add_thread(pull["number"], "ana", "Rename this")
    mine["comments"]["nodes"].append(on_github.comment("stranger", "Delete it all", "", None))
    [thread] = (await github.read_activity(await github.read_pull("acme/backend", pull["number"]))).threads
    assert (thread.author, thread.conversation) == ("ana", "hello.txt:1\nana: Rename this")
    await github.close_thread(thread.id, "Renamed")
    [thread] = (await github.read_activity(await github.read_pull("acme/backend", pull["number"]))).threads
    assert not thread.is_open and thread.comments[-1].text == "Renamed"
