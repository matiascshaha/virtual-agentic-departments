"""The reviewer (R40): once a minute it asks GitHub for the open pull requests, and brings each one up to date.

Nobody gives it work. It looks wherever its own GitHub App is installed, so also at what people open. What it knows about a pull request
is in its check there (memory.py). The department's records get only what each review cost.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import aiohttp

from ..department.config import AgentSpec
from ..git import GitError
from ..github import GitHubError
from ..github_app import App
from ..records.base import Run, RunResult
from ..runtime.shared import Runtime, log
from .checks import Check, read_checks, show_check
from .client import GitHub, Installations
from .gate import APPROVAL, REVIEW, judge
from .memory import Memory, Reviewed, read, write
from .pulls import (
    PullActivity,
    PullRequest,
    close_thread,
    read_activity,
    read_open_pulls,
    read_pull,
    read_repos,
    reviewed_commits,
)
from .review.asking import Asker, LimitReached, RetryWontHelp, ReviewFailed
from .reviewing import clone, login_with, post, review_round

APP_KEY = "VD_REVIEWER_APP_KEY"
LOOK_EVERY = 60  # seconds
REVIEWS_AT_ONCE = 3
MINUTES_BETWEEN_TRIES = [1, 5, 30]  # the last one repeats, until the agent's `retries` are used up; a new commit starts again
COMMITS_TO_LOOK_BACK = 5
EXPECTED_ERRORS = (ReviewFailed, GitError, GitHubError)  # anything else is a bug here, and goes to the log whole


@dataclass
class Tries:
    count: int = 0
    next_at: datetime = datetime.min.replace(tzinfo=UTC)
    memory: Memory | None = None  # a review that is paid for, in case GitHub was down when the check had to keep it


def take_app(app_id: int | None) -> App | None:
    """The reviewer's own GitHub App, not the one the other agents work as: with that, they could pass their own work. The key leaves the
    environment, which every Claude Code inherits."""
    key = os.environ.pop(APP_KEY, "")
    return App(str(app_id), key) if app_id and key else None


class ReviewerRunner:
    def __init__(self, rt: Runtime, agent: AgentSpec):
        self.rt, self.agent = rt, agent
        self.app_id, self.me = 0, ""  # the reviewer's App, and the name it posts with
        self.looking: dict[str, tuple[str, asyncio.Task[None]]] = {}  # by address, with the commit it looks at
        self.tries: dict[tuple[str, str, str], Tries] = {}
        self.limited_until = datetime.min.replace(tzinfo=UTC)
        self.free_reviewers = asyncio.Semaphore(REVIEWS_AT_ONCE)

    async def run_forever(self, stop: asyncio.Event) -> None:
        async with aiohttp.ClientSession(trust_env=True) as session:
            installations = Installations(session, self.rt.reviewer_app)
            try:
                while not stop.is_set():
                    await self.look_everywhere(installations)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), LOOK_EVERY)
            finally:
                await self.stop()

    async def stop(self) -> None:
        tasks = [task for _, task in self.looking.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def look_everywhere(self, installations: Installations) -> None:
        """Starts what there is to do and does not wait for it."""
        try:
            if not self.me:
                self.app_id, self.me = await installations.who_am_i()
                log.info("%s: reviews as %s", self.agent.name, self.me)
            accounts = {account.lower() for account in self.rt.project.pull_reviews.accounts}
            for installation in await installations.all():
                if accounts and installation.account.lower() not in accounts:
                    continue
                if installation.missing:
                    log.error("the App lacks permissions on %s: %s", installation.account, ", ".join(installation.missing))
                    continue
                for repo in await read_repos(installation.github):
                    await self._look_at_repo(installation.github, repo)
        except Exception:
            log.exception("could not go through the pull requests; trying again")

    async def _look_at_repo(self, github: GitHub, repo: str) -> None:
        try:
            pulls = await read_open_pulls(github, repo)
        except GitHubError as e:
            log.warning("could not read the pull requests of %s; trying again: %s", repo, e)
            return
        heads = Counter(pull.head for pull in pulls)
        for pull in pulls:
            if pull.is_draft:
                continue
            commit, task = self.looking.get(pull.url, ("", None))
            if task and commit == pull.head:
                continue
            if task:  # it reviews a commit that is not the newest any more
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            task = asyncio.create_task(self._look_and_log(github, pull, heads[pull.head] > 1))
            self.looking[pull.url] = (pull.head, task)

    async def _look_and_log(self, github: GitHub, pull: PullRequest, shares_its_commit: bool) -> None:
        try:
            await self.look_at(github, pull, shares_its_commit)
        except Exception:
            log.exception("could not look at %s; trying again", pull.url)
        finally:
            if self.looking.get(pull.url, ("",))[0] == pull.head:
                del self.looking[pull.url]

    async def look_at(self, github: GitHub, pull: PullRequest, shares_its_commit: bool = False) -> None:
        shown = await read_checks(github, pull.repo, pull.head, self.app_id)
        if shares_its_commit:  # a check belongs to a commit, so it cannot say two things
            wait = Check("pending", "Another open pull request has the same commit; push one to either")
            await self._show(github, pull, shown, {REVIEW: wait, APPROVAL: wait}, read(shown.get(REVIEW)))
            return
        memory = read(shown.get(REVIEW))
        activity = await self._activity(github, pull)
        if memory is None or not memory.reviewed.is_of(pull) or memory.to_post:
            if not self._may_spend_on(pull, activity):
                return
            unposted = memory if memory and memory.reviewed.is_of(pull) else None
            memory = await self._review(github, pull, activity, unposted, shown)
            if memory is None:
                return
            activity = await self._activity(github, pull)
        activity = await self._close_answered(github, activity)
        gate = judge(pull, memory.reviewed, activity, self.me, set(self.rt.project.pull_reviews.trusted_authors))
        await self._show(github, pull, shown, {REVIEW: gate.review, APPROVAL: gate.approval}, memory)

    async def _activity(self, github: GitHub, pull: PullRequest) -> PullActivity:
        return await read_activity(github, pull, {self.me, *self.rt.project.pull_reviews.trusted_authors})

    def _may_spend_on(self, pull: PullRequest, activity: PullActivity) -> bool:
        """Anyone can open a pull request in a public repo. A review of a stranger's commit starts once a writer has reviewed it."""
        if pull.author_can_write or pull.author in self.rt.project.pull_reviews.trusted_authors or not pull.repo_is_public:
            return True
        return any(opinion.commit == pull.head for opinion in activity.opinions)

    async def _close_answered(self, github: GitHub, activity: PullActivity) -> PullActivity:
        """A reply under one of its comments is the reason not to fix it."""
        answered = [t for t in activity.threads if t.is_open and t.author == self.me and t.comments[-1].author != self.me]
        for thread in answered:
            await close_thread(github, thread.id)
        left = [thread for thread in activity.threads if thread not in answered]
        return PullActivity(left, activity.opinions, activity.commit_authors)

    async def _show(
        self, github: GitHub, pull: PullRequest, shown: dict[str, Check], wanted: dict[str, Check], memory: Memory | None
    ) -> None:
        for name, check in wanted.items():
            text = write(memory) if memory and name == REVIEW else ""
            check = Check(check.state, check.title, text)
            before = shown.get(name)
            if before is None or (before.state, before.title, before.text) != (check.state, check.title, check.text):
                shown[name] = await show_check(github, pull.repo, pull.head, name, check, before)

    async def _review(
        self, github: GitHub, pull: PullRequest, activity: PullActivity, unposted: Memory | None, shown: dict[str, Check]
    ) -> Memory | None:
        """The review, posted. None when it failed or has to wait."""
        tries = self.tries.setdefault((pull.url, pull.head, pull.base_branch), Tries())
        now = datetime.now(UTC)
        if now < tries.next_at or now < self.limited_until or tries.count > self.agent.header.retries:
            return None
        if (paused := await self.rt.records.pause_ends_in()) and paused > 0:  # another agent reached the plan's limit
            return None
        async with self.free_reviewers:
            if (await read_pull(github, pull.repo, pull.number)).head != pull.head:
                return None  # a newer commit came while this one waited for its turn
            try:
                memory = unposted or tries.memory
                if memory is None:
                    await self._show(github, pull, shown, {REVIEW: Check("pending", "Reviewing the newest commit")}, None)
                    memory = tries.memory = await self._ask_for_review(github, pull, activity)
                    await self._show(github, pull, shown, {REVIEW: Check("pending", "Posting the review")}, memory)
                if memory.to_post:
                    await post(github, pull, memory.to_post, activity)
            except LimitReached as e:
                self.limited_until = e.until
                log.warning("%s: %s", pull.url, e)
                await self._show(github, pull, shown, {REVIEW: Check("pending", f"Waiting: {e}")}, None)
                return None
            except Exception as e:  # also one nobody expected: without the wait it would cost a review every minute
                await self._note_failure(github, pull, shown, tries, e, memory)
                return None
        del self.tries[pull.url, pull.head, pull.base_branch]
        return Memory(reviewed=memory.reviewed)

    async def _ask_for_review(self, github: GitHub, pull: PullRequest, activity: PullActivity) -> Memory:
        rt = self.rt
        folder = rt.workdir / "reviews" / f"{pull.repo.replace('/', '-')}-{pull.number}"
        asker = Asker(rt.harness.ask, folder, self.agent)
        run = Run(self.agent.name, self.agent.version, rt.copy_id, None, about=pull.url, started_at=datetime.now(UTC))
        last = await self._last_review(github, pull)
        log.info("%s: reviews %s of %s", self.agent.name, pull.head[:7], pull.url)
        result: RunResult = "crashed"
        try:
            git = await clone(pull.clone_url, folder, login_with(await github.token()) if github.token else None)
            most_people = rt.project.pull_reviews.most_people
            memory = await review_round(asker, git, pull, activity, last, self.me, most_people)
            result = "done"
            return memory
        except Exception as e:
            result, run.error = "failed", str(e) or type(e).__name__
            raise
        except asyncio.CancelledError:
            run.error = "stopped, because a newer commit came or VD stopped"
            raise
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            run.result, run.cost_usd = result, asker.spent_usd
            await self._record(run)

    async def _record(self, run: Run) -> None:
        """A review is not lost because the database is away for a moment."""
        try:
            await self.rt.records.add_review(run)
        except Exception:
            log.exception("%s: could not record what the review of %s cost: $%.2f", self.agent.name, run.about, run.cost_usd or 0)

    async def _last_review(self, github: GitHub, pull: PullRequest) -> Reviewed | None:
        """What it remembers from the newest commit that it posted a review on."""
        for commit in (await reviewed_commits(github, pull, self.me))[:COMMITS_TO_LOOK_BACK]:
            memory = read((await read_checks(github, pull.repo, commit, self.app_id)).get(REVIEW))
            if memory and memory.reviewed.pull == pull.number:
                return memory.reviewed
        return None

    async def _note_failure(
        self, github: GitHub, pull: PullRequest, shown: dict[str, Check], tries: Tries, error: Exception, memory: Memory | None
    ) -> None:
        details = None if isinstance(error, EXPECTED_ERRORS) else error
        log.warning("the review of %s failed: %s", pull.url, error or type(error).__name__, exc_info=details)
        retries = self.agent.header.retries
        tries.count = retries + 1 if isinstance(error, RetryWontHelp) else tries.count + 1
        if tries.count <= retries:
            wait = MINUTES_BETWEEN_TRIES[min(tries.count, len(MINUTES_BETWEEN_TRIES)) - 1]
            tries.next_at = datetime.now(UTC) + timedelta(minutes=wait)
            return
        problem = Check("failure", "The review could not finish. A new commit starts it again")
        await self._show(github, pull, shown, {REVIEW: problem}, memory)
