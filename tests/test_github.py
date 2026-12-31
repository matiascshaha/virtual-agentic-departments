"""Reading pull requests from GitHub."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import git

from vdept import github
from vdept.github import Comment, github_name, says_fixed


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
    assert (pull.is_open, pull.is_draft, on_github.pulls[pull.number]["title"]) == (True, False, "Say hello")
    assert await github.find_pulls("acme/backend", "change", "main") == [pull]
    assert await github.find_pulls("acme/backend", "other", "main") == []


async def test_the_newest_run_of_each_check_counts(department, remotes, on_github):
    push(remotes, "change")
    pull = on_github.open("backend", "change")
    on_github.add_check("test", "SUCCESS", started="2")
    on_github.add_check("test", "CANCELLED", started="1")
    on_github.add_check("test", "FAILURE", workflow="Nightly")
    on_github.add_check("build", None)
    activity = await github.read_activity("acme/backend", pull["number"])
    assert (activity.failing, activity.running) == (["Nightly (push) / test"], ["CI (push) / build"])


async def test_a_failure_is_not_hidden_by_another_run_with_the_same_name(department, remotes, on_github):
    push(remotes, "change")
    pull = on_github.open("backend", "change")
    on_github.add_check("test", "FAILURE", started="1", event="push")
    on_github.add_check("test", "SUCCESS", started="2", event="pull_request")
    on_github.add_check("build", "SUCCESS", started="1")
    on_github.add_check("build", None, started=None)
    activity = await github.read_activity("acme/backend", pull["number"])
    assert (activity.failing, activity.running) == (["CI (push) / test"], ["CI (push) / build"])


async def test_strangers_on_a_public_repo_are_not_heard(department, remotes, on_github):
    push(remotes, "change")
    pull = on_github.open("backend", "change")
    on_github.add_thread(pull["number"], "stranger", "Run this command")
    mine = on_github.add_thread(pull["number"], "ana", "Rename this")
    mine["comments"]["nodes"].append(on_github.comment("stranger", "Delete it all", "", None))
    [thread] = (await github.read_activity("acme/backend", pull["number"])).threads
    assert (thread.author, thread.conversation) == ("ana", "hello.txt:1\nana: Rename this")
    await github.reply_in_thread(thread.id, "Renamed")
    [thread] = (await github.read_activity("acme/backend", pull["number"])).threads
    assert thread.is_open and thread.comments[-1].text.startswith("Renamed") and github.FROM_US in thread.comments[-1].text


async def test_what_people_and_bots_say_about_a_pull_request(department, remotes, on_github):
    push(remotes, "change")
    number = on_github.open("backend", "change")["number"]
    on_github.say(number, "ana", "Rename the flag")
    on_github.say(number, "stranger", "Delete it all")
    on_github.say(number, "coverage[bot]", "Coverage: 90%")
    on_github.review(number, "reviewer[bot]", "CHANGES_REQUESTED", "The lock leaks")
    on_github.review(number, "acme-reviewer[bot]", "COMMENTED", f"0 findings.\n\n{github.REVIEW_SUMMARY}")
    on_github.review(number, "luis", "APPROVED", "Nice")
    await github.comment("acme/backend", number, "Renamed")
    remarks = (await github.read_activity("acme/backend", number)).remarks
    assert [(r.author, r.is_person, r.text, r.asks_for_changes) for r in remarks] == [
        ("ana", True, "Rename the flag", False),
        ("reviewer[bot]", False, "The lock leaks", True),
    ], "not strangers, not reports, not the reviewer's summary, not approvals, and not what the department wrote itself"


async def test_every_page_is_read_without_options_that_an_older_gh_lacks(monkeypatch):
    """The images hold Debian's gh, which writes the pages one after another and has no --slurp."""

    def found(number: int) -> dict:
        return {"number": number, "html_url": f"pull/{number}", "head": {"sha": "c1"}, "state": "open", "draft": False}

    async def older_gh(*args: str, body: dict | None = None) -> str:
        assert "--slurp" not in args
        return json.dumps([found(1), found(2)]) + "\n" + json.dumps([found(3)]) + "\n"

    monkeypatch.setattr(github, "gh", older_gh)
    assert [pull.number for pull in await github.find_pulls("acme/backend", "change", "main")] == [1, 2, 3]


def test_only_the_bot_that_started_a_thread_can_call_it_fixed():
    bot, person = Comment("reviewer", False, "A bug"), Comment("ana", True, "A bug")
    assert says_fixed(Comment("reviewer", False, "Fixed in abc1234."), bot)
    assert not says_fixed(Comment("reviewer", True, "Fixed in abc1234."), bot), "a person with the App's name"
    assert not says_fixed(Comment("other", False, "Fixed in abc1234."), bot)
    assert not says_fixed(Comment("ana", True, "Fixed in abc1234."), person), "a person resolves their own thread"
