"""What happens to a pull request after it was opened (R51).

Every manager's machine looks at the open pull requests on GitHub, about once a minute each. The agent that built the
change hears what it has to fix, also when it had finished: it goes on with its memory. Its manager hears when the pull
request is merged, closed or stuck. Each piece of news is told once.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

from ..github import FROM_US, PullActivity, github_name, read_activity
from ..records.base import GITHUB, Message, Pull, Task
from .gate import ROUNDS
from .shared import Runtime, log


@dataclass
class News:
    key: str  # the same news is told once
    text: str
    by_person: bool = False
    is_round: bool = True  # whether it counts as one more try that did not pass


async def watch_pulls(rt: Runtime) -> None:
    for pull in await rt.records.due_pulls(rt.pulls_every):
        try:
            for item in await tell_news(rt, pull):
                await rt.send_saved(item)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("could not see how %s is doing; trying again later: %s", pull.url, e)


async def look(rt: Runtime, pull: Pull) -> PullActivity:
    repo = rt.project.repo(pull.repo)
    on_github = repo and github_name(repo.url)
    if not on_github:
        raise LookupError(f"{pull.repo} is not one of the project's GitHub repos any more")
    return await read_activity(on_github, pull.number)


async def tell_news(rt: Runtime, pull: Pull) -> list[Task | Message]:
    activity, main = await look(rt, pull), rt.project.repo(pull.repo).branch
    agent = await rt.records.get_agent(pull.agent_id)
    manager_id = agent.manager_id or agent.id
    whose = "Your own pull request" if agent.id == manager_id else f"The pull request of {agent.label}"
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
    news = [item for item in find_news(activity, main) if item.key not in pull.told]
    rounds = _rounds(pull, activity, news)
    if not news and rounds == pull.failed_rounds:
        return []
    updated, tell = replace(pull, told=[*pull.told, *(item.key for item in news)], failed_rounds=rounds), []
    if news:
        found = "\n".join(item.text for item in news)
        is_stuck = rounds > ROUNDS and agent.id != manager_id
        text = (
            f"{whose} is stuck: {pull.url} (repos/{pull.repo}). {ROUNDS} fixes in a row did not get it through. What is wrong now:\n{found}\n\n"
            f"Decide what to do: give {agent.id} better instructions, give the piece to another agent, or ask the person."
            if is_stuck
            else f"News from GitHub about your pull request {pull.url} (repos/{pull.repo}, branch {pull.branch}):\n{found}\n\n"
            "Fix what is right, commit it on that branch, and answer what you do not change with answer_on_pull_request."
        )
        tell = [Message(agent.request_id, GITHUB, manager_id if is_stuck else agent.id, text)]
    return await rt.records.update_pull(updated, pull.told, tell)


def _rounds(pull: Pull, activity: PullActivity, news: list[News]) -> int:
    if any(item.by_person for item in news):
        return 0
    if any(item.is_round for item in news):
        return pull.failed_rounds + 1
    is_clean = activity.passing and not activity.failing and not activity.running and not any(t.is_open for t in activity.threads)
    return 0 if is_clean else pull.failed_rounds


def find_news(activity: PullActivity, main: str) -> list[News]:
    news = []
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
        if thread.is_open and FROM_US not in thread.comments[-1].text:
            text = f"- An open comment (thread {thread.id}) at {thread.conversation}"
            news.append(News(f"{thread.id}:{len(thread.comments)}", text, by_person=thread.comments[-1].is_person))
    for remark in activity.remarks:
        asks = "asks for changes" if remark.asks_for_changes else "wrote"
        news.append(News(remark.id, f"- {remark.author} {asks}: {remark.text or '(no text)'}", by_person=remark.is_person))
    return news
