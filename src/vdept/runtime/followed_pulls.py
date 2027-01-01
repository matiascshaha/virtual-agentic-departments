"""Pull requests that a person asked to hear about (R75). They can be anyone's, as long as the repo is one of the project's.

Every manager's machine looks at them, as it does at VD's own (pull_news.py), and no agent runs for it. The news goes straight to the
conversation where the person asked. A crash between telling and saving tells it twice, which is better than not at all.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace

from ..department.config import Project
from ..github import FROM_US, UNREAD, GitHubError, PullActivity, github_name, is_in, one_line, read_activity
from ..messages.envelope import Envelope
from ..records.base import GITHUB, FollowedPull
from ..records.describe import first_line
from ..reviewer.gate import APPROVAL
from .shared import Runtime, log

PULL_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
NOT_THERE = "Could not resolve to a"  # what GitHub answers when there is no such repo or pull request, or the login may not see it
LONGEST_REMARK = 300
MOST_COMMENTS = 3  # on lines of the code, shown one by one


class CannotFollow(Exception):
    """Says why, for the person."""


def address(project: Project, repo: str, number: int | str) -> str:
    """The web address of a pull request of the project. ``repo`` is a name such as "shop" or "acme/shop", or empty for the only one."""
    org = project.github_org
    listed = [(one.name, name) for one in project.repos if one.name != project.context_repo and (name := github_name(one.url))]
    if not repo and (org or len(listed) != 1):
        raise CannotFollow("Which repo is it in? Give me the link to the pull request, please.")
    for short, full in listed:
        if not repo or repo.lower() in (short.lower(), full.lower(), full.lower().partition("/")[2]):
            return f"https://github.com/{full}/pull/{number}"
    full = repo if "/" in repo else f"{org}/{repo}"
    if org and is_in(org, full):
        return f"https://github.com/{full}/pull/{number}"
    place = f"github.com/{org}" if org else ", ".join(full for _, full in listed) or "no repo on GitHub"
    raise CannotFollow(f"I can only follow pull requests of this project, and it has {place}.")


def name_of(url: str) -> str:
    """Such as shop #12."""
    repo, number = PULL_URL.match(url).groups()
    return f"{repo.partition('/')[2]} #{number}"


async def tell_followers(rt: Runtime) -> None:
    for followed in await rt.records.due_followed(rt.pulls_every):
        try:
            await _tell(rt, followed)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("could not see how %s is doing; trying again later: %s", followed.url, e)


async def _tell(rt: Runtime, followed: FollowedPull) -> None:
    repo, number = PULL_URL.match(followed.url).groups()
    try:
        activity = await read_activity(repo, int(number))
    except GitHubError as e:
        if NOT_THERE not in str(e):
            raise
        text = f"I cannot find {followed.url}, or may not see it, so I stopped following it."
        await _post(rt, followed, text, needs_person=False)
        return await rt.records.unfollow_pull(followed.conversation, followed.url)
    lines, told, has_failed = news_of(activity, followed.told)
    if lines:
        link = f"[{name_of(followed.url)}]({followed.url})"
        text = f"{link}: {lines[0]}" if len(lines) == 1 else "\n".join([f"{link}:", *(f"- {line}" for line in lines)])
        await _post(rt, followed, text, has_failed)
    if activity.status != "open":
        await rt.records.unfollow_pull(followed.conversation, followed.url)
    elif told != followed.told:
        await rt.records.update_followed(replace(followed, told=told))


def news_of(activity: PullActivity, told: list[str] | None) -> tuple[list[str], list[str], bool]:
    """What to say, what the person knows then, and whether a check failed. At the first look what was written before is old news,
    and how the checks are is not."""
    if activity.status != "open":
        return (
            [f"it was {'merged' if activity.status == 'merged' else 'closed without being merged'}. That was the last news about it."],
            [],
            False,
        )
    written = {f"{thread.id}:{len(thread.comments)}": thread for thread in activity.threads}
    remarks = {remark.id: remark for remark in activity.remarks}
    approvals = dict(activity.approvals)
    checks_before = next((key for key in told or [] if key.startswith("checks:")), None)
    checks, lines, has_failed = checks_before, [], False
    waits = f"/ {APPROVAL}"  # the reviewer's check, which waits for a person
    running = [name for name in activity.running if name != UNREAD and not name.endswith(waits)]
    if (activity.failing or activity.passing) and not running:
        checks = f"checks:{activity.head}:{','.join(activity.failing) or 'passed'}"
        if checks != checks_before:
            has_failed, count = bool(activity.failing), len(activity.failing) + len(activity.passing)
            lines.append(
                (
                    f"{len(activity.failing)} of {count} checks failed: {', '.join(map(_as_code, activity.failing))}."
                    if has_failed
                    else f"{'all ' + str(count) + ' checks' if count > 1 else 'its check'} passed."
                )
                + (" It has more checks, which I cannot see." if UNREAD in activity.running else "")
            )
    elif (
        running and checks != f"checks:{activity.head}:{','.join(activity.failing) or 'passed'}" and not (checks or "").endswith(":passed")
    ):
        checks = None  # one that failed runs again, so how it ends is news, also when it fails again
    if told is not None:
        for key, author in approvals.items():
            lines += [f"{author} approved it."] if key not in told else []
        for key, remark in remarks.items():
            verb = "asks for changes" if remark.asks_for_changes else "wrote"
            said = _short(remark.text)
            lines += [f"{remark.author} {verb}{f': {said}' if said else '.'}"] if key not in told else []
        new = [(thread.place, thread.comments[-1]) for key, thread in written.items() if key not in told and thread.is_open]
        comments = [f"{last.author} at {place}: {_short(last.text)}" for place, last in new if FROM_US not in last.text]
        more = len(comments) - MOST_COMMENTS
        lines += [*comments[:MOST_COMMENTS], *([f"and {more} more comment{'s' if more > 1 else ''} on the code."] if more > 0 else [])]
    return lines, [*([checks] if checks else []), *approvals, *remarks, *written], has_failed


def _as_code(name: str) -> str:
    """The name of a check can come from anyone's pull request, so a link in it must not work."""
    return f"`{one_line(name).replace('`', '')}`"


def _short(text: str) -> str:
    return first_line(re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL), LONGEST_REMARK)


async def _post(rt: Runtime, followed: FollowedPull, text: str, needs_person: bool) -> None:
    payload = {
        "conversation": followed.conversation,
        "url": followed.url,
        "text": text,
        "person": followed.person if needs_person else None,
    }
    await rt.send(rt.names.humans_outbox, Envelope(type="pull.news", request_id="", from_=GITHUB, to="human", payload=payload))
