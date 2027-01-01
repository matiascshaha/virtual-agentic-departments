"""The manager runner: light while it waits, and safe to stop between messages (R1, R22).

Requests and scope assignments arrive on the manager role's queues. Each is for one manager,
an agent in the records (R48) with its own mailbox. A copy becomes that manager by taking its
lock; one copy can be several managers. If a copy dies, its locks run out and a sweep lets
another copy take each manager over, reloading its session and plan. The model is called only
when a message arrives in a manager's mailbox, so an idle manager costs nothing but a
connection.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import replace
from functools import partial

from ..backends.base import Delivery
from ..department.config import AgentSpec
from ..git import Git, GitError, clone, git_env
from ..github import GitHubError
from ..harness.base import HarnessRequest, ToolError
from ..messages.envelope import Envelope
from ..records.base import GITHUB, PERSON, STOPPED, Agent, Lock, LockLost, Message, Task
from ..records.sessions import AgentSession
from .attached import bring_files
from .daily_limit import is_held
from .followed_pulls import tell_followers
from .heartbeat import heartbeat, while_locked
from .listening import decide
from .pauses import run_through_limits
from .places import place_for_turn
from .plan import DECISIONS, REQUIREMENTS, plan_path, push_context, skeleton
from .pull_news import watch_pulls
from .pull_requests import open_pulls, push_unfinished
from .repos import checkout_repos, merged_commits, refresh
from .sending import OUTAGE, send_unsent, tell_person_once
from .shared import UNWATCHED, Runtime, Turn, log, system_prompt
from .stopping import Stopped, end_run, until_stopped
from .stopping import words as about_stop
from .team import describe
from .tools import manager_tools, share_context
from .wake_ups import MOST_WAKE_UPS, count, give_up, has_something_coming, wake, words
from .worker import backoff

OUTAGE_TRIES = 8  # two hours
STARTED_BY_ITSELF = {  # by the channel of a request that no person sent
    "schedule": "This request started by itself, on a schedule",
    "backlog": "The person put this goal on the list of work, and it is its turn now",
    "hello": "VD was just added to a Slack channel, and introduces itself there",
    "event": "VD started this request by itself, because of what it saw on GitHub. No person asked for it, so it adds nothing to the requirements",
}


class ManagerRunner:
    def __init__(self, rt: Runtime, agent: AgentSpec):
        self.rt, self.agent = rt, agent
        self.active: dict[str, asyncio.Task] = {}

    @property
    def role(self) -> str:
        return self.agent.name

    async def run_forever(self, stop: asyncio.Event) -> None:
        names = self.rt.names
        loops = [
            asyncio.create_task(self._intake(names.requests(self.role), names.requests_consumer(self.role), stop)),
            asyncio.create_task(self._intake(names.tasks(self.role), names.role_consumer(self.role), stop)),
            asyncio.create_task(self._intake(names.mail_notices(self.role), names.mail_notices_consumer(self.role), stop)),
            asyncio.create_task(self._sweep(stop)),
            asyncio.create_task(self._watch_pulls(stop)),
            asyncio.create_task(self._serve_channels(stop)),
        ]
        try:
            await stop.wait()
        finally:
            for task in loops + list(self.active.values()):
                task.cancel()
            await asyncio.gather(*loops, *self.active.values(), return_exceptions=True)

    async def _intake(self, subject: str, durable: str, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                delivery = await self.rt.backend.bus.pull(subject, durable, self.rt.poll_timeout)
                if delivery is None:
                    continue
                try:
                    env = Envelope.from_bytes(delivery.data)
                except ValueError:
                    log.error("%s: dropping a message that is not a valid envelope", self.role)
                    await delivery.ack()
                    continue
                if env.type == "mail.waiting":
                    await self.take_mail(delivery, env.agent_id)
                    continue
                if await self.rt.records.get_agent(env.agent_id or "") is None:
                    log.error("%s: dropping a message for %s, which is not in the records", self.role, env.agent_id)
                    await delivery.ack()
                    continue
                await self.rt.send_to_agent(env.agent_id, env)
                await delivery.ack()
                self.try_take(env.agent_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: intake error; continuing", self.role)
                await asyncio.sleep(1)

    async def take_mail(self, delivery: Delivery, agent_id: str | None) -> None:
        """Keep the notice on the queue until the mailbox is empty, so the last copy is not scaled away before that."""
        me = await self.rt.records.get_agent(agent_id or "")  # none when it only had to start this copy
        has_mail = me and me.status != "done" and await self.rt.backend.bus.has_messages(self.rt.names.mailbox(agent_id))
        if has_mail and not (await self.rt.records.stopped(me.request_id)).is_stopped:  # when it goes on, there is a new notice
            self.try_take(agent_id)
            await delivery.nak(delay=self.rt.renew_every)
        else:
            await delivery.ack()

    async def _sweep(self, stop: asyncio.Event) -> None:
        """Send tasks that were saved but not sent, and take over managers that have mail and whose lock has run out."""
        while not stop.is_set():
            await asyncio.sleep(self.rt.renew_every)
            try:
                await send_unsent(self.rt.backend, self.rt.names, self.rt.registry.managers())
                for agent_id in await self.rt.records.unfinished(self.role):
                    if agent_id not in self.active and await self.rt.backend.bus.has_messages(self.rt.names.mailbox(agent_id)):
                        self.try_take(agent_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: sweep error; continuing", self.role)

    async def _serve_channels(self, stop: asyncio.Event) -> None:
        """Say what to do with the new messages of a channel, when `vd slack` asks (R79)."""
        while not stop.is_set():
            try:
                await self.rt.backend.bus.serve(self.rt.names.listening(self.role), partial(decide, self.rt, self.role))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: could not answer about a channel; continuing", self.role)
                await asyncio.sleep(1)

    async def _watch_pulls(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await watch_pulls(self.rt)
                await tell_followers(self.rt)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: could not look at the pull requests; continuing", self.role)
            await asyncio.sleep(self.rt.pulls_every)

    def try_take(self, agent_id: str) -> None:
        """Not async, so nothing can run between the check and the entry in active."""
        if agent_id in self.active:
            return
        task = asyncio.create_task(ManagerAtWork(self, agent_id).run())
        self.active[agent_id] = task
        task.add_done_callback(lambda _: self.active.pop(agent_id, None))


class ManagerAtWork:
    """One manager on this machine, for as long as it holds that manager's lock."""

    def __init__(self, runner: ManagerRunner, agent_id: str):
        self.rt, self.agent, self.id = runner.rt, runner.agent, agent_id
        self.workspace = self.rt.workdir / "managers" / f"{agent_id}-{self.rt.copy_id[-6:]}"
        self.repos: dict[str, Git] = {}
        self.context: Git | None = None
        self.lock: Lock | None = None
        self.last_wake_up: str | None = None  # only the newest counts, or mail that was handled in between would add one more each time

    async def run(self) -> None:
        rt, records = self.rt, self.rt.records
        mailbox, consumer = rt.names.mailbox(self.id), rt.names.mailbox_consumer(self.id)
        closed = False
        try:
            if (await records.stopped((await records.get_agent(self.id)).request_id)).is_stopped:
                return  # its mail stays in the mailbox until a person writes again (R68)
            self.lock = await records.take(self.id, rt.copy_id)
            if self.lock is None:
                return
            me = await records.get_agent(self.id)
            if me.status == "done":
                return
            async with while_locked(rt, self.lock):
                task = await records.latest_task(self.id)
                if task.is_finished:  # a copy saved the result, then crashed before everyone knew
                    closed = await self.close(me, task)
                    if closed:
                        return
                if not await self.try_prepare(me, task):
                    return
                await rt.agent_event("started", me, summary="took the scope")
                while not closed and not (await records.stopped(me.request_id)).is_stopped:
                    if await is_held(rt, me.request_id):
                        await asyncio.sleep(rt.poll_timeout)
                        continue
                    delivery = await rt.backend.bus.pull(mailbox, consumer, rt.poll_timeout)
                    if delivery is not None:
                        async with place_for_turn(rt, self.lock, delivery):
                            closed = await self.handle(delivery)
        except asyncio.CancelledError:
            raise
        except LockLost as e:
            log.warning("%s: %s; stopped", self.agent.name, e)
        except Exception:
            log.exception("%s: %s stopped on an error; another copy can take it over", self.agent.name, self.id)
        finally:
            if self.lock:  # without it, the folder belongs to the copy in this process that holds the lock
                shutil.rmtree(self.workspace, ignore_errors=True)
            try:
                if closed:  # first, because a follow-up can start this manager again once the lock is free
                    await rt.backend.bus.delete_consumer(mailbox, consumer)
            finally:
                if self.lock:
                    await records.release(self.lock)

    async def close(self, me: Agent, task: Task) -> bool:
        """Last of all the manager is marked done: until then, another copy takes it over and tells again.
        Returns False when a message came too late for this task, so the manager goes on with that one."""
        await self.report_back(me, task)
        next_task = await self.rt.records.close(self.lock)
        if next_task:
            await self.rt.send_saved(next_task)
        return next_task is None

    async def report_back(self, me: Agent, task: Task) -> None:
        if me.manager_id is None or "from" not in task.details:  # otherwise the result was saved as messages
            await self.rt.report_back(me, task)

    async def try_prepare(self, me: Agent, task: Task) -> bool:
        """Prepare the workspace. The mail stays and the manager is taken again later, but whoever waits for it hears of it once."""
        try:
            await self.prepare(me, task)
        except Exception as e:
            log.exception("%s: could not prepare %s; trying again later", self.agent.name, self.id)
            failed = me.failed_starts + 1
            if failed == self.agent.header.retries + 1:
                await self.report_failed_start(me, task, failed, str(e))
            await self.rt.records.set_failed_starts(self.lock, failed)
            return False
        if me.failed_starts:
            await self.rt.records.set_failed_starts(self.lock, 0)
        return True

    async def report_failed_start(self, me: Agent, task: Task, count: int, error: str) -> None:
        """Only told, not saved: the task itself has not been looked at yet."""
        summary = f"The manager cannot start on its messages: {error}\n\nNothing is lost: they are kept, and it goes on trying."
        failure = {"tried": f"{count} attempt(s) to prepare the workspace", "failed": error}
        await self.rt.report_back(me, replace(task, status="blocked", result=summary, details={"failure": failure}))
        await self.rt.agent_event("failed", me, summary=error)

    async def prepare(self, me: Agent, task: Task) -> None:
        """Clone the context repo, and the repos in project.yaml on the manager's own branch (a manager picks
        the repo per task, and may make small changes itself). It opens an organization's repos when it needs them."""
        rt = self.rt
        await refresh(rt)
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        self.workspace.mkdir(parents=True)
        context_name = rt.project.context_repo
        code_repos = [r.name for r in rt.project.repos if r.name != context_name]
        self.repos = await checkout_repos(rt, code_repos, self.workspace / "repos", me)
        if context_name:
            self.context = await clone(rt.repo(context_name), self.workspace / "context", self.agent.name)
            path = plan_path(self.context.path, me.branch)
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(skeleton(me, task.instructions))
                await self.save_context(f"{me.label}: start plan")

    async def save_context(self, message: str, turn: Turn | None = None) -> None:
        if self.context is None:
            return
        pushed = await (share_context(turn, message) if turn else push_context(self.rt, self.context, message))
        if pushed.problem:
            log.warning("%s: could not push the plan: %s", self.id, pushed.problem)
        elif pushed.overtaken:
            log.warning("%s: another request changed %s or %s at the same time, and its version was kept", self.id, REQUIREMENTS, DECISIONS)

    async def sync_repos(self, me: Agent) -> None:
        """Before a turn: each repo on the manager's branch or, when that has nothing of its own, on the latest main."""
        merged = await merged_commits(self.rt, me)
        for name, git in list(self.repos.items()):
            main = self.rt.repo(name).branch
            try:
                await push_unfinished(self.rt, self.lock, git, me, name, f"{me.label}: work left from an earlier turn")
                await git("fetch", "-q", "origin")
                await git.checkout_branch(me.branch, main, merged)
            except (GitError, GitHubError) as e:
                log.warning("%s: before a turn: %s: %s", self.id, name, e)

    async def push_repos(self, me: Agent) -> None:
        """After a turn: push any change the manager made itself and did not hand in."""
        for name, git in list(self.repos.items()):  # a turn that was stopped can still be opening one
            try:
                await push_unfinished(self.rt, self.lock, git, me, name, f"{me.label}: manager's own change")
            except (GitError, GitHubError) as e:
                log.warning("%s: %s: %s", self.id, name, e)

    async def refresh_context(self) -> None:
        if self.context is None:
            return
        base = self.rt.repo(self.rt.project.context_repo).branch
        if await self.context.remote_branch_exists(base):
            await self.context("pull", "-q", "--rebase", "origin", base, check=False)

    async def handle(self, delivery: Delivery) -> bool:
        """Handle one message with one model turn. Returns True when the scope closed."""
        rt, records, lock = self.rt, self.rt.records, self.lock
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            await delivery.ack()
            return False
        message = None
        if env.message_id:
            message = await records.get_message(env.message_id)
            if message is None or message.is_read:  # sent twice, or the copy that handled it crashed right after
                await delivery.ack()
                return False
        me, task = await records.get_agent(self.id), await records.latest_task(self.id)
        stop = await records.stopped(me.request_id)
        if stop.is_stopped and delivery.num_delivered > 1:  # just now. The message waits, and stays one that was tried before
            await delivery.nak(delay=rt.poll_timeout)
            return False
        if stop.is_stopped:  # sent anew, so that this does not count as a try
            await rt.send(rt.names.mailbox(self.id), env)
            await delivery.ack()
            return False
        if env.type in ("request.new", "task.assigned") and env.task_id != task.id:
            await delivery.ack()  # an earlier task of this manager, which it has finished
            return False
        if env.type == "scope.open" and (
            env.id != (self.last_wake_up or env.id)
            or env.payload["task_id"] != task.id
            or task.status != "working"
            or await has_something_coming(rt, me)
        ):
            await delivery.ack()  # it went on in the meantime
            return False
        if env.task_id == task.id and delivery.num_delivered == 1 and task.status != "waiting":
            await delivery.ack()  # the manager's own task, sent twice
            return False
        if "from" in task.details and task.status == "waiting" and env.task_id != task.id:
            # The manager had finished, and got a new task while older mail was still on its way, such as a late report. It reads
            # the task first, or it could finish something it has not seen. The mail is sent anew, so that this does not count as a try.
            await asyncio.sleep(rt.poll_timeout)
            await rt.send(rt.names.mailbox(self.id), env)
            await delivery.ack()
            return False
        await refresh(rt)
        await self.refresh_context()
        await self.sync_repos(me)
        await records.begin(lock, task.id)
        turn = Turn(rt=rt, agent=self.agent, me=me, lock=lock, workspace=self.workspace, repos=self.repos, context=self.context)
        turn.plan_branch = me.branch
        session = AgentSession(rt.records, lock)
        request = HarnessRequest(
            agent=await rt.as_asked(self.agent, me.request_id),
            system_prompt=system_prompt(rt, self.agent),
            prompt=await self.prompt(env, message, me, task, is_retry=delivery.num_delivered > 1),
            cwd=self.workspace,
            session_id=session.id,
            resume=await session.exists(),
            session=session,
            tools=manager_tools(turn),
            max_budget_usd=self.agent.header.max_budget_usd,
            timeout_s=self.agent.header.timeout_minutes * 60,
            env=git_env(self.agent.name),
            skills=rt.skills_of(self.agent.name),
        )
        try:
            async with heartbeat(rt, delivery, None), until_stopped(rt, me.request_id, stop):
                result = await run_through_limits(turn, request, task.id if env.task_id == task.id else None)
        except Stopped:
            async with heartbeat(rt, delivery, None):
                await self.cut_off(me, task, env, turn)
            await delivery.ack()
            return False
        try:
            await self.save_context(f"{me.label}: plan update after {env.type} from {env.from_}", turn)
        except (GitError, ToolError) as e:
            log.warning("%s: %s", self.id, e)
        await self.push_repos(me)

        if result.is_error:
            attempts = delivery.num_delivered
            if attempts <= self.agent.header.retries and "budget" not in (result.error or "").lower():
                log.warning("%s: turn failed (attempt %d): %s; retrying", self.id, attempts, result.error)
                await delivery.nak(delay=backoff(attempts, rt.retry_base))
                return False
            if await self.waits_out(me, env, attempts, result.error or ""):
                await delivery.nak(delay=rt.outage_delay)
                return False
            failure = {"tried": f"{attempts} attempt(s)", "failed": result.error}
            error = f"Manager turn failed after {attempts} attempt(s): {result.error}"
            await self.report(me, task, "blocked", error, {"failure": failure}, env.message_id)
            await delivery.ack()
            await rt.agent_event("failed", me, env.task_id, result.error or "", result.cost_usd or 0.0)
            return False

        # A manager that wrote to the person has told them what it needs, or that it answered: it is their turn.
        has_stopped = turn.outcome is None and not turn.wrote_to_person and not await has_something_coming(rt, me)
        still_asks = task.status == "blocked" and "failure" not in task.details and not _answers(message, me)
        if has_stopped and count(env) == MOST_WAKE_UPS:
            async with heartbeat(rt, delivery, None):
                turn.outcome, turn.model = await give_up(turn), ""  # VD wrote that itself
        outcome = turn.outcome
        if turn.closed:
            turn.closed = await self.report(me, task, "done", outcome.summary, {"model": turn.model}, env.message_id)
        elif outcome is not None:
            await self.report(me, task, "blocked", outcome.summary, {"model": turn.model}, env.message_id)
        elif message:
            await records.mark_read(lock, [message.id])
        if outcome is None and still_asks:  # it finished as blocked before, and this message was not the answer
            await records.report(lock, task.id, "blocked", task.result, finished=False, agent_status="blocked")
        elif outcome is None and has_stopped:
            self.last_wake_up = await wake(rt, me, task, count(env))
        await delivery.ack()
        summary = outcome.summary if outcome else f"handled {env.type} from {env.from_}"
        await rt.agent_event(outcome.status if outcome else "turn", me, env.task_id, summary, result.cost_usd or 0.0)
        return turn.closed

    async def cut_off(self, me: Agent, task: Task, env: Envelope, turn: Turn) -> None:
        """The person stopped the request during this turn. What it did so far is kept, and the scope stays open for what they write next."""
        await end_run(turn)
        try:
            await self.save_context(f"{me.label}: plan so far, when the person stopped the work", turn)
        except (GitError, ToolError) as e:
            log.warning("%s: %s", self.id, e)
        await self.push_repos(me)
        await self.rt.records.report(self.lock, task.id, "blocked", STOPPED, finished=False, agent_status="blocked", read=env.message_id)
        await self.rt.agent_event("blocked", me, env.task_id, STOPPED)

    async def waits_out(self, me: Agent, env: Envelope, attempts: int, error: str) -> bool:
        """Whether to go on trying, slowly. An outage would otherwise end one goal of the backlog after the other within minutes,
        and none of them would go on by itself afterwards. Its mail keeps the goal at work, so no other one starts meanwhile."""
        slow_tries = attempts - self.agent.header.retries
        is_final = "budget" in error.lower() or "timed out after" in error  # the run's own limits
        if is_final or slow_tries > OUTAGE_TRIES or not await self.rt.records.started_by_itself(me.request_id):
            return False
        if slow_tries == 1:
            text = f"This work cannot go on right now: {error}\n\nNothing is lost. VD tries again every 15 minutes, for two hours."
            notice = Message(me.request_id, me.id, PERSON, text, id=f"{OUTAGE}{env.id}")
            await tell_person_once(self.rt.backend, self.rt.names, notice)
        return True

    async def report(self, me: Agent, task: Task, status: str, summary: str, details: dict | None = None, read: str | None = None) -> bool:
        """Save and send how it went. Returns True when the scope closed. A blocked one stays open: it goes on once it has its answer."""
        is_done = status == "done"
        tell = await self.rt.results(me, task, status, summary, model=(details or {}).get("model", "")) if "from" in task.details else []
        to_send = await self.rt.records.report(
            self.lock,
            task.id,
            status,
            summary,
            finished=is_done,
            agent_status="working" if is_done else status,
            details=details,
            read=read,
            tell=tell,
        )
        task, is_closed = await self.rt.records.get_task(task.id), False
        if is_done:
            is_closed = await self.close(me, task)
        else:
            await self.report_back(me, task)
        for item in to_send:  # after closing, so whoever gets the answer sees that the request is done
            await self.rt.send_saved(item)
        return is_closed

    async def prompt(self, env: Envelope, message: Message | None, me: Agent, task: Task, is_retry: bool = False) -> str:
        p, team = env.payload, await self.rt.records.team(me.id)
        is_unwatched = await self.rt.records.started_by_itself(me.request_id)
        if env.task_id == task.id and task.details.get("from") == GITHUB:
            head = (
                f"News from GitHub:\n\n{task.instructions}\n\nYou had finished this {'scope' if me.manager_id else 'request'}, and it is open "
                "again. See to it, check that main still does what was asked, and call finish."
            )
        elif env.task_id == task.id and (sender := task.details.get("from")):
            head = (
                f"{'The person' if sender == PERSON else f'Agent {sender}'} wrote:\n\n{task.instructions}\n\n"
                f"You had finished this {'scope' if me.manager_id else 'request'}, and it is open again. If they ask for something new, put "
                "it in your plan with success criteria of its own, and untick the reviews that must happen again. If a question is all "
                "there is, the summary you give finish is the answer. Call finish when you are done."
            )
        elif env.type == "request.new":
            channel = task.details.get("channel", "a channel")
            head = (
                f"{STARTED_BY_ITSELF.get(channel, f'A person sent a new request through {channel}')}:\n\n{task.instructions}\n\n"
                f"You are the entry manager for request {me.request_id}. Plan it, split it, and see it through. "
                "If it spans several services, delegate each service as a scope to the manager role."
            )
        elif message and message.sender == GITHUB:
            head = f"News from GitHub:\n\n{message.text}\n\nUpdate your plan. Once every piece is on main, check the criteria there and finish."
        elif message and message.sender == PERSON:
            head = (
                f"The person wrote:\n\n{message.text}\n\nIf they ask for something new, put it in your plan with success criteria of its "
                "own. Answer a question with message_human."
            )
            if is_unwatched:  # it can come before the first turn about the work itself has succeeded
                head += f"\n\nThe work this is about:\n\n{task.instructions}"
        elif message:
            head = f"Message from {env.from_} (agent {env.reply_to}):\n\n{message.text}\n\nReply with send_message to {env.reply_to} if it needs an answer."
        elif env.type == "scope.open":
            head = words(env, me)
        elif env.type == "task.assigned":
            head = f"{env.from_} (agent {env.reply_to}) gave you the scope `{me.name}` of request {me.request_id}:\n\n{task.instructions}"
            if task.details.get("criteria"):
                head += "\n\nTheir success criteria for your scope:\n" + "\n".join(f"- {c}" for c in task.details["criteria"])
        elif env.type in ("task.done", "task.blocked"):
            status = env.type.split(".")[1]
            about = ", ".join(filter(None, [env.task_id, env.reply_to and f"agent {env.reply_to}", p.get("name")]))
            head = f"{env.from_} reports {status}{f' ({about})' if about else ''}:\n\n{p.get('summary', '')}"
            if routed := p.get("routed"):
                head += (
                    f"\n\nBy route, the result also went on to {routed['role']} (agent {routed['agent_id']}), which will report back here."
                )
            if p.get("failure"):
                f = p["failure"]
                head += f"\n\nFailure details: tried {f.get('tried')}; failed: {f.get('failed')}; suggested next step: {f.get('next_step')}. Retry with feedback, reassign, re-split or escalate."
        else:
            head = f"{env.type} from {env.from_}:\n\n{p}"
        if is_retry:
            head += (
                "\n\nYou were given this message before, but that turn did not finish. Some of its work may be done already: "
                "check the agents below and the plan before you assign anything again."
            )
        if stopped := await about_stop(self.rt, me, task, message, env.sent_at):
            head = stopped + head
        where = [
            f"Your agent id: {me.id}. Parent: {me.manager_id or 'the person (channel)'}.",
            f"Your branch: {me.branch}, for the plan and for changes you make yourself.",
            "Agents you started (the report of each one comes as a message of its own):\n" + "\n".join(map(describe, team))
            if team
            else "Agents you started: none.",
        ]
        if pulls := await open_pulls(self.rt, me.request_id, me.id, *(member.agent.id for member in team)):
            where.append(
                "Pull requests that are not merged yet:\n" + "\n".join(f"- repos/{p.repo}: {p.url}, by {p.agent_id}" for p in pulls)
            )
        if attached := await bring_files(self.rt, me.request_id, self.workspace):
            where.append(attached)
        if in_use := await self.rt.records.files_in_use():
            where.append(
                "Files that workers are in now, over all requests. A task that needs one of them waits, and do not change them yourself:\n"
                + "\n".join(f"- {', '.join(files)}: {agent_id}" for agent_id, files in in_use.items())
            )
        if self.context is not None:
            where.append(
                f"Your plan: context/{plan_path(self.context.path, me.branch).relative_to(self.context.path)} (read it first; update it with update_plan)."
            )
            where.append(
                f"The project's requirements: context/{REQUIREMENTS}. Read them before you plan."
                if (self.context.path / REQUIREMENTS).is_file()
                else f"The project has no requirements document yet. The first one goes in context/{REQUIREMENTS}: open the requirements-doc skill before you write it."
            )
            where.append(
                f"The project's design decisions: context/{DECISIONS}. Read them before you plan."
                if (self.context.path / DECISIONS).is_file()
                else f"The project has no design decisions written down yet. The first one goes in context/{DECISIONS}."
            )
        if self.repos:
            where.append(
                f"Repos, checked out on your branch {me.branch}: " + ", ".join(f"repos/{n}" for n in self.repos) + ". "
                "While you have no change of your own there, that is the latest main. Changes you commit are pushed at the end of your "
                "turn; open_pull_request hands them in."
            )
        if self.rt.project.github_org:
            where.append("Other repos are not checked out, also not those you opened before a restart: open_repo does it.")
        if is_unwatched:
            where.append(UNWATCHED.format(more="once when pull requests wait for them to be merged, "))
        return head + "\n\n" + "\n".join(where)


def _answers(message: Message | None, me: Agent) -> bool:
    """Whether this is from whoever hears that the manager is blocked."""
    return message is not None and (message.sender == me.manager_id if me.manager_id else message.can_answer)
