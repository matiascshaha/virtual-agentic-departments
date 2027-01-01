"""What happens to a pull request after it was opened (R51).

Every manager's machine looks at the open pull requests on GitHub, about once a minute each. The agent that built the
change hears what it has to fix, also when it had finished: it goes on with its memory. Its manager hears when the pull
request is merged, closed or stuck. For a manager's own pull request that is the manager itself, except that whoever is above it hears
when it is stuck. Each piece of news is told once.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace

from ..git import GitError
from ..github import FROM_REVIEWER, GitHubError, PullActivity, github_name, read_activity
from ..records.base import FOR_PERSON, GITHUB, GONE, Agent, Message, Pull, Task
from ..reviewer.gate import REVIEW, UNFINISHED
from .gate import ROUNDS
from .merging import keys_for, merge_when_ready, reviewer_of
from .repos import refresh
from .shared import Runtime, log

NO_REPO = "Could not resolve to a Repository"  # what GitHub answers when there is none, or the login may not see it


@dataclass
class News:
    key: str  # the same news is told once
    text: str
    by_person: bool = False
    is_round: bool = True  # whether it counts as one more try that did not pass


async def watch_pulls(rt: Runtime) -> None:
    pulls = await rt.records.due_pulls(rt.pulls_every)
    try:
        if pulls:
            await refresh(rt)
    except GitError as e:
        log.warning("%s", e)
    for pull in pulls:
        try:
            for item in await tell_news(rt, pull):
                await rt.send_saved(item)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("could not see how %s is doing; trying again later: %s", pull.url, e)


class RepoGone(LookupError):
    """The repo of a pull request left the organization, or has another name now, so no agent can work on it, at least for now."""


def repo_on_github(rt: Runtime, pull: Pull) -> str:
    """Repos come and go in an organization, so there the pull request's own address counts. GitHub follows it when a repo is renamed."""
    if rt.project.github_org:
        return github_name(pull.url.partition("/pull/")[0])
    repo = rt.repos.get(pull.repo)
    if on_github := repo and github_name(repo.url):
        return on_github
    raise LookupError(f"{pull.repo} is not one of the project's GitHub repos any more")


async def look(rt: Runtime, pull: Pull) -> PullActivity:
    """Whoever calls this looked shortly before which repos there are."""
    try:
        repo = repo_on_github(rt, pull)
        activity = await read_activity(repo, pull.number, reviewer_of(rt, repo))
    except GitHubError as e:
        if rt.project.github_org and NO_REPO in str(e):
            raise RepoGone(f"The repo {pull.repo} is gone from GitHub, or VD may not see it any more") from e
        raise
    if activity.status == "open" and pull.repo not in rt.repos:  # only possible in an organization
        if not rt.has_looked:
            raise LookupError(f"it is not known yet whether {rt.project.github_org} still has {pull.repo}")
        raise RepoGone(f"The repo {pull.repo} was archived, renamed or moved, or VD may not work in it any more")
    return activity


def who_hears(rt: Runtime, agent: Agent) -> str:
    """Who has to know what became of an agent's pull request: the manager whose scope it is in. A manager's own is in its own scope."""
    return agent.id if agent.manager_id is None or rt.registry.is_manager(agent.role) else agent.manager_id


async def waits_for_answer(rt: Runtime, me: Agent, pull: Pull) -> bool:
    """Whether a manager's own pull request is stuck, and whoever gave it the work has not written to it since that news. So each answer
    is good for one more fix."""
    if pull.failed_rounds <= ROUNDS:
        return False
    is_about_it = re.compile(re.escape(pull.url) + r"(?!\d)")  # and not about number 12 when this is number 1
    about = [
        message.sender
        for message in await rt.records.messages([me.request_id])
        if (message.sender == GITHUB and is_about_it.search(message.text))
        or (message.recipient == me.id and (message.sender == me.manager_id if me.manager_id else message.can_answer))
    ]
    return not about or about[-1] == GITHUB


async def note_gone(rt: Runtime, pull: Pull, *tell: Message) -> list[Task | Message]:
    return await rt.records.update_pull(replace(pull, told=[*pull.told, GONE]), pull.told, tell)


async def tell_news(rt: Runtime, pull: Pull) -> list[Task | Message]:
    agent = await rt.records.get_agent(pull.agent_id)
    manager_id = who_hears(rt, agent)
    try:
        activity = await look(rt, pull)
    except RepoGone as e:
        if pull.is_gone:
            return []
        text = f"{e}. So nobody works on {pull.url} now, and you can finish without it. If the work is still needed, ask the person."
        return await note_gone(rt, pull, Message(agent.request_id, GITHUB, manager_id, text))
    told, main = keys_for(rt, [key for key in pull.told if key != GONE]), activity.base
    whose = "Your own pull request" if agent.id == manager_id else f"The pull request of {agent.label}"
    is_reviewed = activity.status == "open" and reviewer_of(rt, repo_on_github(rt, pull)) is not None
    news = [item for item in find_news(activity, main, is_reviewed) if item.key not in pull.told] if activity.status == "open" else []
    tell = []
    if activity.status == "open" and not news:
        step = await merge_when_ready(rt, repo_on_github(rt, pull), pull, agent, activity)
        if step.is_merged:
            activity = replace(activity, status="merged")
        elif step.for_person:
            told.append(FOR_PERSON)
            text = f"VD does not merge {pull.url} (repos/{pull.repo}) by itself: {step.for_person}. Ask the person once to look at it and merge it."
            tell.append(Message(agent.request_id, GITHUB, manager_id, text))
        elif step.note:
            told.append(step.note)
    if activity.status != "open":
        text = (
            f"{whose} was merged: {pull.url}. Its change is on {main} of repos/{pull.repo} now."
            if activity.status == "merged"
            else f"{whose} was closed without being merged: {pull.url}. Its work is still on the branch {pull.branch} of repos/{pull.repo}. "
            "Find out why, for example from its comments, and decide what to do about this piece."
        )
        return await rt.records.update_pull(
            replace(pull, status=activity.status), pull.told, [Message(agent.request_id, GITHUB, manager_id, text)]
        )
    rounds = _rounds(pull, activity, news, is_reviewed)
    if not news and rounds == pull.failed_rounds and told == pull.told:
        return []
    updated = replace(pull, told=[*told, *(item.key for item in news)], failed_rounds=rounds)
    if news:
        found = "\n".join(item.text for item in news)
        is_stuck = rounds > ROUNDS
        next_step = (
            f"Decide what to do: give {agent.id} better instructions, give the piece to another agent, or ask the person."
            if agent.manager_id
            else "Do not fix it once more yourself. Close it and give the piece to a worker, or ask the person with message_human and go on "
            "after the answer."
        )
        text = (
            f"{'The pull request of ' + agent.label if agent.manager_id else whose} is stuck: {pull.url} (repos/{pull.repo}). "
            f"{ROUNDS} fixes in a row did not get it through. What is wrong now:\n{found}\n\n{next_step}"
            if is_stuck
            else f"News from GitHub about your pull request {pull.url} (repos/{pull.repo}, branch {pull.branch}):\n{found}\n\n"
            "Fix what is right, commit it on that branch, and answer what you do not change with answer_on_pull_request."
        )
        tell = [Message(agent.request_id, GITHUB, agent.manager_id or agent.id if is_stuck else agent.id, text)]
    return await rt.records.update_pull(updated, pull.told, tell)


def _rounds(pull: Pull, activity: PullActivity, news: list[News], is_reviewed: bool) -> int:
    if any(item.by_person for item in news):
        return 0
    if any(item.is_round for item in news):
        return pull.failed_rounds + 1
    if is_reviewed and (REVIEW in activity.verdicts or any(FROM_REVIEWER in thread.comments[0].text for thread in activity.threads)):
        # Only the reviewer knows whether the last fix helped, and it passes nothing that has an open thread.
        is_fine = REVIEW in activity.verdicts and activity.verdicts[REVIEW].state == "success"
    else:
        is_fine = activity.passing and not any(thread.is_open for thread in activity.threads)
    return 0 if is_fine and not activity.failing and not activity.running else pull.failed_rounds


def find_news(activity: PullActivity, main: str, is_reviewed: bool = False) -> list[News]:
    """``is_reviewed``: the department's reviewer looks at each commit (R40). What it found is told once it has failed the newest commit, and
    again when a later one still does not fix it."""
    news = []
    review = activity.verdicts.get(REVIEW)
    has_failed = review is not None and review.state == "failure" and review.title != UNFINISHED
    if activity.has_conflict and not activity.is_draft:
        how = f"In your clone, run `git fetch origin` and `git merge origin/{main}`, fix the files, and commit."
        news.append(News(f"conflict:{activity.head}", f"- It conflicts with {main}. {how}", is_round=False))
    if activity.failing and not activity.running and not activity.is_draft:
        news.append(
            News(
                f"failing:{activity.head}",
                f"- These checks fail on GitHub: {', '.join(activity.failing)}. `gh pr checks` links to their logs.",
            )
        )
    for thread in activity.threads:
        if not thread.is_unanswered or (is_reviewed and thread.is_finding and not has_failed):
            continue
        key = f"{thread.id}:{len(thread.comments)}" + (f":{activity.head}" if is_reviewed and thread.is_finding else "")
        text = f"- An open comment (thread {thread.id}) at {thread.conversation}"
        news.append(News(key, text, by_person=thread.comments[-1].is_person))
    for remark in activity.remarks:
        asks = "asks for changes" if remark.asks_for_changes else "wrote"
        news.append(News(remark.id, f"- {remark.author} {asks}: {remark.text or '(no text)'}", by_person=remark.is_person))
    return news
