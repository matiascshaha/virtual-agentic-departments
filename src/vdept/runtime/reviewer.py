from __future__ import annotations

import asyncio
import contextlib
import shutil
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta

from ..department.config import AgentSpec, Repo
from ..git import Git, GitError, clone
from ..github import (
    GitHubError,
    PullActivity,
    PullRequest,
    Status,
    my_login,
    read_activity,
    read_issue_texts,
    read_open_pulls,
    read_pull,
    set_status,
)
from ..messages.envelope import Envelope, Event
from ..records.base import Run
from ..review.asking import Asker, RetryWontHelp, ReviewFailed
from ..review.change_review.logic import DEPTHS
from ..review.comments import finding_comment
from ..review.existing_code import files_for_tonight, find_bugs_in_existing_code, post_issue
from ..review.merge_gate import REVIEW_STATUS, is_reviewed, judge_gate
from ..review.pull_review import post_finished_review, review_pull
from ..review.reviewed_repos import reviewed_repos
from ..review.storage import (
    FailedTries,
    FinishedReview,
    Night,
    PullState,
    load_failed_tries,
    load_finished_review,
    load_night,
    load_requester,
    load_state,
    save_failed_tries,
    save_finished_review,
    save_night,
    save_state,
)
from .heartbeat import heartbeat
from .review_requests import is_waiting_for_manager, take_request, tell_about_closed_pulls, tell_about_push, tell_if_news, tell_requester
from .shared import Runtime, log

NIGHTLY_HOUR_UTC = 3
REVIEWS_AT_ONCE = 3
MINUTES_BETWEEN_TRIES = [1, 5, 30]
EXPECTED_ERRORS = (ReviewFailed, GitError, GitHubError)


class ReviewerRunner:
    def __init__(self, rt: Runtime, agent: AgentSpec):
        self.rt, self.agent = rt, agent
        self.login = ""
        self.looking: dict[str, asyncio.Task] = {}
        self.free_reviewers = asyncio.Semaphore(REVIEWS_AT_ONCE)
        self.requests = asyncio.Lock()

    @property
    def role(self) -> str:
        return self.agent.name

    async def run_forever(self, stop: asyncio.Event) -> None:
        loops = [
            asyncio.create_task(self._repeat(stop, self._take_one_message, 0)),
            asyncio.create_task(self._repeat(stop, self._look_at_open_pulls, self.rt.review_every)),
            asyncio.create_task(self._repeat(stop, self._review_tonight, self.rt.review_every)),
        ]
        try:
            await stop.wait()
        finally:
            running = [*loops, *self.looking.values()]
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    async def _repeat(self, stop: asyncio.Event, step, pause: float) -> None:
        while not stop.is_set():
            try:
                await step()
            except Exception:
                log.exception("%s: %s failed; trying again", self.role, step.__name__)
                await asyncio.sleep(1)
            await asyncio.sleep(pause)

    async def _take_one_message(self) -> None:
        names = self.rt.names
        delivery = await self.rt.backend.bus.pull(names.tasks(self.role), names.role_consumer(self.role), self.rt.poll_timeout)
        if delivery is None:
            return
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            log.error("%s: dropping a message that is not a valid envelope", self.role)
        else:
            async with self.requests:
                await take_request(self.rt, self.role, env)
        await delivery.ack()

    async def _look_at_open_pulls(self) -> None:
        for repo, name in reviewed_repos(self.rt.project):
            try:
                pulls = await read_open_pulls(name)
                commits = Counter(pull.head for pull in pulls if pull.author_can_write)
                for pull in pulls:
                    if not pull.is_draft and pull.url not in self.looking:
                        task = asyncio.create_task(self._look_and_log(repo, pull, commits[pull.head] > 1))
                        self.looking[pull.url] = task
                        task.add_done_callback(lambda _, url=pull.url: self.looking.pop(url, None))
                async with self.requests:
                    await tell_about_closed_pulls(self.rt, self.role, name, {pull.number for pull in pulls})
            except GitHubError as e:
                log.warning("%s: could not go through the pull requests of %s; trying again later: %s", self.role, name, e)

    async def _look_and_log(self, repo: Repo, pull: PullRequest, shares_its_commit: bool) -> None:
        try:
            await self.look_at(repo, pull, shares_its_commit)
        except Exception:
            log.exception("%s: could not look at %s; trying again later", self.role, pull.url)

    async def look_at(self, repo: Repo, pull: PullRequest, shares_its_commit: bool = False) -> None:
        key = f"review/{pull.repo}/{pull.number}"
        if not await self.rt.backend.leases.acquire(key, self.rt.copy_id):
            return
        try:
            async with heartbeat(self.rt, None, lambda: self.rt.backend.leases.renew(key, self.rt.copy_id)) as lost:
                await self._bring_up_to_date(repo, pull, shares_its_commit, lost)
        finally:
            await self.rt.backend.leases.release(key, self.rt.copy_id)

    async def _bring_up_to_date(self, repo: Repo, pull: PullRequest, shares_its_commit: bool, lost: asyncio.Event) -> None:
        self.login = self.login or await my_login()
        state = await load_state(self.rt.backend.blobs, pull)
        activity = await read_activity(pull)
        if not (is_reviewed(pull, state) or await self._may_spend_on(pull, activity)):
            return
        if not is_reviewed(pull, state):
            if await is_waiting_for_manager(self.rt, pull):
                wanted = Status("PENDING", "Reviewed again when the manager asks with open_pull_request")
                await self._correct_statuses(pull, activity.statuses, {REVIEW_STATUS: wanted})
                async with self.requests:
                    await tell_about_push(self.rt, self.role, pull)
                return
            state = await self._review(repo, pull, state, activity.statuses, lost)
            if state is None:
                return
            activity = await read_activity(pull)
        gate = judge_gate(pull, state, activity, self.login, self.rt.project.review.trusted_authors)
        wanted = gate.statuses
        if shares_its_commit:
            wanted = {name: Status("PENDING", "Another open pull request has the same commit; push one to either") for name in wanted}
        await self._correct_statuses(pull, activity.statuses, wanted)
        async with self.requests:
            await tell_if_news(self.rt, self.role, pull, gate)

    async def _may_spend_on(self, pull: PullRequest, activity: PullActivity) -> bool:
        if pull.author_can_write or pull.author == self.login or not pull.repo_is_public:
            return True
        if any(opinion.commit == pull.head for opinion in activity.opinions):
            return True
        return await load_requester(self.rt.backend.blobs, pull.repo, pull.number) is not None

    async def _correct_statuses(self, pull: PullRequest, shown: dict[str, Status], wanted: dict[str, Status]) -> None:
        for name, status in wanted.items():
            if shown.get(name) != status:
                await set_status(pull, name, status)

    async def _review(
        self, repo: Repo, pull: PullRequest, last: PullState | None, shown: dict[str, Status], lost: asyncio.Event
    ) -> PullState | None:
        blobs = self.rt.backend.blobs
        tries = await load_failed_tries(blobs, pull)
        if tries.count > self.agent.header.retries:
            await self._give_up(pull, tries, shown)
            return None
        if datetime.now(UTC) < tries.retry_at:
            return None
        wait = timedelta(minutes=MINUTES_BETWEEN_TRIES[min(tries.count, len(MINUTES_BETWEEN_TRIES) - 1)])
        async with self.free_reviewers:
            if (await read_pull(pull.repo, pull.number)).head != pull.head:
                return None
            tries = tries.model_copy(update={"count": tries.count + 1, "retry_at": datetime.now(UTC) + wait})
            await save_failed_tries(blobs, pull.repo, pull.number, tries)
            try:
                finished = await load_finished_review(blobs, pull)
                if finished is None or not is_reviewed(pull, finished.state):
                    finished = await self._ask_for_review(repo, pull, last)
                    await save_finished_review(blobs, pull, finished)
                if lost.is_set():
                    raise ReviewFailed("another copy took over this pull request")
                await post_finished_review(pull, finished)
            except EXPECTED_ERRORS as e:
                log.warning("%s: the review of %s failed: %s", self.role, pull.url, e)
                count = self.agent.header.retries + 1 if isinstance(e, RetryWontHelp) else tries.count
                await save_failed_tries(blobs, pull.repo, pull.number, tries.model_copy(update={"problem": str(e), "count": count}))
                return None
        await save_state(blobs, pull, finished.state)
        await save_failed_tries(blobs, pull.repo, pull.number, FailedTries())
        return finished.state

    async def _ask_for_review(self, repo: Repo, pull: PullRequest, last: PullState | None) -> FinishedReview:
        job, depth = f"{pull.repo}#{pull.number}", DEPTHS[repo.review]
        await set_status(pull, REVIEW_STATUS, Status("PENDING", "Reviewing the newest commit"))
        async with self._checked_out(repo, f"{pull.repo}-{pull.number}", job, pull.title, depth.budget_multiplier) as (git, asker):
            return await review_pull(asker, git, pull, depth, last, self.login, self.rt.project.review.most_people)

    @contextlib.asynccontextmanager
    async def _checked_out(self, repo: Repo, folder: str, job: str, title: str, budget: float) -> AsyncIterator[tuple[Git, Asker]]:
        rt = self.rt
        workspace = rt.workdir / "reviews" / f"{folder.replace('/', '-')}-{rt.copy_id[-6:]}"
        asker = Asker(rt.harness, self.agent, workspace, self.agent.header.max_budget_usd * budget)
        event = Event(type="started", agent=self.role, job=job, request_id=job, copy_id=rt.copy_id, summary=title[:300])
        await rt.event(event)
        run, result, error = Run(self.role, self.agent.version, rt.copy_id, about=job), "crashed", ""
        await rt.records.start_run(run)
        try:
            yield await clone(repo, workspace, self.role), asker
            result = "done"
        except EXPECTED_ERRORS as e:
            result, error = "failed", str(e)
            await rt.event(event.model_copy(update={"type": "failed", "cost_usd": asker.spent_usd, "summary": error[:300]}))
            raise
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
            await rt.end_run(run, result, asker.spent_usd, error)
        await rt.event(event.model_copy(update={"type": "done", "cost_usd": asker.spent_usd}))

    async def _give_up(self, pull: PullRequest, tries: FailedTries, shown: dict[str, Status]) -> None:
        if not tries.has_given_up:
            problem = f"The review of {pull.url} could not finish: {tries.problem}. A new commit or open_pull_request starts it again."
            await tell_requester(self.rt, self.role, pull.repo, pull.number, "blocked", problem)
            given_up = tries.model_copy(update={"has_given_up": True})
            await save_failed_tries(self.rt.backend.blobs, pull.repo, pull.number, given_up)
        wanted = Status("ERROR", "The review could not finish. A new commit starts it again")
        await self._correct_statuses(pull, shown, {REVIEW_STATUS: wanted})

    async def _review_tonight(self) -> None:
        now = datetime.now(UTC)
        if self.rt.project.review.nightly and now.hour >= NIGHTLY_HOUR_UTC:
            for repo, name in reviewed_repos(self.rt.project):
                await self.review_night(repo, name, now.date())

    async def review_night(self, repo: Repo, name: str, tonight: date) -> None:
        blobs = self.rt.backend.blobs
        last = await load_night(blobs, name)
        if last and last.day >= tonight:
            return
        last_file = last.last_file if last else ""
        await save_night(blobs, name, Night(day=tonight, last_file=last_file))
        self.login = self.login or await my_login()
        depth = DEPTHS[repo.review]
        try:
            async with self._checked_out(repo, f"nightly-{name}", f"{name}#nightly", "Nightly review", depth.budget_multiplier) as (
                git,
                asker,
            ):
                files = files_for_tonight((await git("ls-files", "-z")).output.split("\0"), last_file)
                if not files:
                    return
                await save_night(blobs, name, Night(day=tonight, last_file=files[-1]))
                posted_before = await read_issue_texts(name, self.login)
                findings = await find_bugs_in_existing_code(asker, git, files, depth, posted_before)
                for finding in await post_issue(name, tonight, findings) if findings else []:
                    log.warning("%s: security finding in %s, kept out of the public issue:\n%s", self.role, name, finding_comment(finding))
        except EXPECTED_ERRORS as e:
            log.warning("%s: the nightly review of %s failed: %s", self.role, name, e)
