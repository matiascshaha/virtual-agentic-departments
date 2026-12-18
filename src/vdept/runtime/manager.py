"""The manager runner: light while it waits, and safe to stop between messages (R1, R22).

Requests and scope assignments arrive on the manager role's queues. Each becomes a job
(request/scope/manager) with its own mailbox and a record in the job registry. A copy
takes a job by taking its lease; one copy can hold several jobs. If a copy dies, its
leases expire and a sweep lets another copy take each job over, reloading its session
and plan. The model is called only when a message arrives in a job's mailbox, so an idle
manager costs nothing but a connection.
"""

from __future__ import annotations

import asyncio
import shutil

from ..backends.base import Delivery
from ..department.config import AgentSpec
from ..git import Git, GitError, clone, git_env, push_work, sync_team_branch
from ..harness.base import HarnessRequest
from ..messages.envelope import Envelope, Event
from ..messages.naming import JobKey, token
from .heartbeat import heartbeat
from .jobs import JobRecord
from .plan import branch_name, plan_path, skeleton
from .shared import Runtime, Turn, log, system_prompt
from .tools import manager_tools
from .worker import backoff, checkout_repos

ROOT_SCOPE = "main"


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
                    await self.take_mail(delivery, JobKey.parse(env.payload["job"]))
                    continue
                job = await self.open_job(env)
                await self.rt.send_to_job(str(job), env)
                await delivery.ack()
                self.try_take(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: intake error; continuing", self.role)
                await asyncio.sleep(1)

    async def take_mail(self, delivery: Delivery, job: JobKey) -> None:
        """Keep the notice on the queue until the mailbox is empty, so the last copy is not scaled away before that."""
        record = await self.rt.get_record(str(job))
        is_open = record is not None and record.status == "open"
        if is_open and await self.rt.backend.bus.has_messages(self.rt.names.mailbox(job)):
            self.try_take(job)
            await delivery.nak(delay=self.rt.renew_every)
        else:
            await delivery.ack()

    async def open_job(self, env: Envelope) -> JobKey:
        """Create the job record for a new request or scope assignment (idempotent)."""
        if env.type == "request.new":
            job = JobKey(env.request_id, ROOT_SCOPE, self.role)
            record = JobRecord(
                job=str(job), role=self.role, reply_to=None, depth=0, branch=branch_name(job), spec=env.payload.get("text", "")
            )
        else:
            job = JobKey(env.request_id, token(env.scope or ROOT_SCOPE), self.role)
            record = JobRecord(
                job=str(job),
                role=self.role,
                reply_to=env.reply_to,
                depth=env.depth,
                branch=env.branch or branch_name(job),
                base_branch=env.payload.get("base_branch"),
                spec=env.payload.get("input", ""),
            )
        if await self.rt.get_record(str(job)) is None:
            await self.rt.put_record(record)
        return job

    async def _sweep(self, stop: asyncio.Event) -> None:
        """Take over open jobs that have mail and whose owner's lease has expired."""
        while not stop.is_set():
            await asyncio.sleep(self.rt.renew_every)
            try:
                for key in await self.rt.backend.jobs.keys():
                    if key in self.active:
                        continue
                    record = await self.rt.get_record(key)
                    job = JobKey.parse(key)
                    is_ours = record and record.status == "open" and record.role == self.role
                    if is_ours and await self.rt.backend.bus.has_messages(self.rt.names.mailbox(job)):
                        self.try_take(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: sweep error; continuing", self.role)

    def try_take(self, job: JobKey) -> None:
        """Not async: a copy's own lease never stops it, so nothing may run between the check and the entry in active."""
        key = str(job)
        if key in self.active:
            return
        task = asyncio.create_task(JobWorker(self, job).run())
        self.active[key] = task
        task.add_done_callback(lambda _t, k=key: self.active.pop(k, None))


class JobWorker:
    """Runs one manager job: one scope of one request, held by lease."""

    def __init__(self, runner: ManagerRunner, job: JobKey):
        self.runner, self.rt, self.agent, self.job = runner, runner.rt, runner.agent, job
        self.workspace = self.rt.workdir / "jobs" / f"{job.digest}-{self.rt.copy_id[-6:]}"
        self.repos: dict[str, Git] = {}
        self.context: Git | None = None

    async def run(self) -> None:
        rt, key = self.rt, str(self.job)
        closed = False
        try:
            if not await rt.backend.leases.acquire(key, rt.copy_id):
                return
            record = await rt.get_record(key)
            if record is None or record.status != "open":
                return
            async with heartbeat(rt, None, key) as lost:
                if not await self.try_prepare(record):
                    return
                await rt.event(
                    Event(
                        type="started",
                        agent=self.agent.name,
                        job=key,
                        request_id=self.job.request_id,
                        copy_id=rt.copy_id,
                        summary="took the scope",
                    )
                )
                while not lost.is_set():
                    delivery = await rt.backend.bus.pull(rt.names.mailbox(self.job), rt.names.mailbox_consumer(self.job), rt.poll_timeout)
                    if delivery is None:
                        continue
                    closed = await self.handle(delivery)
                    if closed:
                        break
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s: job %s stopped on an error; another copy can take it over", self.agent.name, key)
        finally:
            await rt.backend.leases.release(key, rt.copy_id)
            if closed:
                await rt.backend.bus.delete_consumer(rt.names.mailbox(self.job), rt.names.mailbox_consumer(self.job))
            shutil.rmtree(self.workspace, ignore_errors=True)

    async def try_prepare(self, record: JobRecord) -> bool:
        """Prepare the workspace. The mail stays and the job is taken again later, but whoever waits for it hears of it once."""
        try:
            await self.prepare(record)
        except Exception as e:
            log.exception("%s: could not prepare job %s; trying again later", self.agent.name, self.job)
            record.failed_starts += 1
            if record.failed_starts == self.agent.header.retries + 1:
                await self.report_failed_start(record, str(e))
            await self.rt.put_record(record)
            return False
        if record.failed_starts:
            record.failed_starts = 0
            await self.rt.put_record(record)
        return True

    async def report_failed_start(self, record: JobRecord, error: str) -> None:
        tried = f"{record.failed_starts} attempt(s) to prepare the workspace"
        summary = f"The manager cannot start on its messages: {error}\n\nNothing is lost: they are kept, and it goes on trying."
        await self.report(record, "blocked", summary, {"failure": {"tried": tried, "failed": error}})
        await self.rt.event(
            Event(
                type="failed",
                agent=self.agent.name,
                job=str(self.job),
                request_id=self.job.request_id,
                copy_id=self.rt.copy_id,
                summary=error[:300],
            )
        )

    async def prepare(self, record: JobRecord) -> None:
        """Clone the context repo, and the project's repos on the team branch (a manager picks
        the repo per task, and may make small changes itself)."""
        rt = self.rt
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        self.workspace.mkdir(parents=True)
        context_name = rt.project.context_repo
        code_repos = [r.name for r in rt.project.repos if r.name != context_name]
        self.repos = await checkout_repos(rt, code_repos, self.workspace / "repos", self.agent.name, record.branch, record.base_branch)
        if context_name:
            self.context = await clone(rt.project.repo(context_name), self.workspace / "context", self.agent.name)
            path = plan_path(self.context.path, self.job)
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(skeleton(self.job, record.reply_to, record.spec))
                await self.save_context(f"{self.job}: start plan")

    async def save_context(self, message: str) -> None:
        if self.context is None:
            return
        if await self.context.commit_all(message):
            base = self.rt.project.repo(self.rt.project.context_repo).branch
            result = await self.context.push(base)
            if not result.ok:
                log.warning("%s: could not push the plan: %s", self.job, result.output.strip()[-300:])

    def _base(self, record: JobRecord, name: str) -> str:
        return record.base_branch or self.rt.project.repo(name).branch

    async def sync_repos(self, record: JobRecord, when: str) -> None:
        """Before a turn: the repos on the team branch with everyone's pushes."""
        for name, git in self.repos.items():
            try:
                note = await sync_team_branch(git, record.branch, self._base(record, name), f"{self.job}: work left from an earlier turn")
            except GitError as e:
                note = str(e)
            if note:
                log.warning("%s: %s %s: %s", self.job, when, name, note)

    async def push_repos(self, record: JobRecord) -> None:
        """After a turn: push any change the manager made itself."""
        for name, git in self.repos.items():
            try:
                note = await push_work(git, record.branch, self._base(record, name), f"{self.job}: manager's own change")
            except GitError as e:
                note = str(e)
            if note:
                log.warning("%s: %s: %s", self.job, name, note)

    async def refresh_context(self) -> None:
        if self.context is None:
            return
        base = self.rt.project.repo(self.rt.project.context_repo).branch
        if await self.context.remote_branch_exists(base):
            await self.context("pull", "-q", "--rebase", "origin", base, check=False)

    async def handle(self, delivery) -> bool:
        """Handle one message with one model turn. Returns True when the scope closed."""
        rt, key = self.rt, str(self.job)
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            await delivery.ack()
            return False
        record = await rt.get_record(key)
        if record is None or record.status != "open":
            await delivery.ack()
            return True
        if self.note_report(record, env):
            await rt.put_record(record)
        await self.refresh_context()
        await self.sync_repos(record, "before")
        turn = Turn(
            rt=rt, agent=self.agent, job=self.job, env=env, workspace=self.workspace, repos=self.repos, context=self.context, record=record
        )
        request = HarnessRequest(
            agent=self.agent,
            system_prompt=system_prompt(rt, self.agent),
            prompt=self.prompt(env, record, is_retry=delivery.num_delivered > 1),
            cwd=self.workspace,
            session_id=self.job.session_id,
            resume=await rt.sessions.exists(self.job.session_id),
            tools=manager_tools(turn),
            max_budget_usd=self.agent.header.max_budget_usd,
            timeout_s=self.agent.header.timeout_minutes * 60,
            env=git_env(self.agent.name),
            skills=rt.skills_of(self.agent.name),
        )
        async with heartbeat(rt, delivery, None):
            result = await rt.harness.run(request)
        try:
            await self.save_context(f"{self.job}: plan update after {env.type} from {env.from_}")
        except GitError as e:
            log.warning("%s: %s", key, e)
        await self.push_repos(record)

        if result.is_error:
            attempts = delivery.num_delivered
            if attempts <= self.agent.header.retries and "budget" not in (result.error or "").lower():
                log.warning("%s: turn failed (attempt %d): %s; retrying", key, attempts, result.error)
                await delivery.nak(delay=backoff(attempts, rt.retry_base))
                return False
            await self.report(
                record,
                "blocked",
                f"Manager turn failed after {attempts} attempt(s): {result.error}",
                {"failure": {"tried": f"{attempts} attempt(s)", "failed": result.error}},
            )
            await delivery.ack()
            await rt.event(
                Event(
                    type="failed",
                    agent=self.agent.name,
                    job=key,
                    request_id=self.job.request_id,
                    task_id=env.task_id,
                    copy_id=rt.copy_id,
                    cost_usd=result.cost_usd,
                    summary=(result.error or "")[:300],
                )
            )
            return False

        if turn.outcome is not None:
            await self.report(record, turn.outcome.status, turn.outcome.summary)
        if turn.closed:
            record = await rt.get_record(key) or record
            record.status = "closed"
            await rt.put_record(record)
        await delivery.ack()
        event_type = turn.outcome.status if turn.outcome else "turn"
        await rt.event(
            Event(
                type=event_type,
                agent=self.agent.name,
                job=key,
                request_id=self.job.request_id,
                task_id=env.task_id,
                copy_id=rt.copy_id,
                cost_usd=result.cost_usd,
                summary=(turn.outcome.summary if turn.outcome else f"handled {env.type} from {env.from_}")[:300],
            )
        )
        return turn.closed

    async def report(self, record: JobRecord, status: str, summary: str, extra: dict | None = None) -> None:
        """Report to the parent job, or to the person when this is the entry manager."""
        rt = self.rt
        payload = {"summary": summary, "job": str(self.job), "branch": record.branch, **(extra or {})}
        if record.reply_to:
            to = JobKey.parse(record.reply_to).role
            env = Envelope(
                type=f"task.{status}",
                request_id=self.job.request_id,
                from_=self.agent.name,
                to=to,
                scope=self.job.scope,
                branch=record.branch,
                payload=payload,
            )
            await rt.send_to_job(record.reply_to, env)
        else:
            env = Envelope(
                type=f"task.{status}",
                request_id=self.job.request_id,
                from_=self.agent.name,
                to="human",
                reply_to=str(self.job),
                scope=self.job.scope,
                payload=payload,
            )
            await rt.send(rt.names.humans_outbox, env)

    def note_report(self, record: JobRecord, env: Envelope) -> bool:
        """Mark the reported task as no longer open. Returns whether the record changed; a repeated report changes nothing."""
        job = env.payload.get("job")
        if env.type not in ("task.done", "task.blocked") or job not in record.open_jobs:
            return False
        if self.rt.registry.is_manager(JobKey.parse(job).role):  # a scope's report names only its job
            if env.type == "task.blocked":
                return False  # it stays open for the answer
            record.open_tasks = {task: open_job for task, open_job in record.open_tasks.items() if open_job != job}
            return True
        if env.task_id is None or record.open_tasks.get(env.task_id) != job:
            return False
        del record.open_tasks[env.task_id]
        if routed_job := env.payload.get("routed_job"):
            record.add_task(env.task_id, routed_job)
        return True

    def prompt(self, env: Envelope, record: JobRecord, is_retry: bool = False) -> str:
        p = env.payload
        if env.type == "request.new":
            head = (
                f"A person sent a new request through {p.get('channel', 'a channel')}:\n\n{p.get('text', '')}\n\n"
                f"You are the entry manager for request {env.request_id}. Plan it, split it, and see it through. "
                "If it spans several services, delegate each service as a scope to the manager role."
            )
        elif env.type == "task.assigned" and p.get("kind") == "message":
            head = f"Message from {env.from_} (job {env.reply_to}):\n\n{p.get('input', '')}\n\nReply with send_message to {env.reply_to} if it needs an answer."
        elif env.type == "task.assigned":
            head = f"{env.from_} (job {env.reply_to}) gave you the scope `{self.job.scope}` of request {env.request_id}:\n\n{p.get('input', '')}"
            if p.get("criteria"):
                head += "\n\nTheir success criteria for your scope:\n" + "\n".join(f"- {c}" for c in p["criteria"])
        elif env.type in ("task.done", "task.blocked"):
            status = env.type.split(".")[1]
            head = f"{env.from_} reports {status} (task {env.task_id}, job {p.get('job')}):\n\n{p.get('summary', '')}"
            if p.get("routed_to"):
                head += (
                    f"\n\nBy route, the result also went on to {p['routed_to']} (job {p.get('routed_job')}), which will report back here."
                )
            if p.get("failure"):
                f = p["failure"]
                head += f"\n\nFailure details: tried {f.get('tried')}; failed: {f.get('failed')}; suggested next step: {f.get('next_step')}. Retry with feedback, reassign, re-split or escalate."
        elif env.type == "human.answer":
            head = f"The person answered:\n\n{p.get('text', '')}"
        else:
            head = f"{env.type} from {env.from_}:\n\n{p}"
        if is_retry:
            head += (
                "\n\nYou were given this message before, but that turn did not finish. Some of its work may be done already: "
                "check the jobs below and the plan before you assign anything again."
            )
        jobs = [f"- {job} ({'open' if job in record.open_jobs else 'reported back'})" for job in record.reports]
        where = [
            f"Your job address: {self.job}. Parent: {record.reply_to or 'the person (channel)'}.",
            f"Team branch: {record.branch}"
            + (f" (base {record.base_branch})." if record.base_branch else " (base: each repo's default branch)."),
            "Jobs you started:\n" + "\n".join(jobs) if jobs else "Jobs you started: none.",
        ]
        if self.context is not None:
            where.append(
                f"Your plan: context/{plan_path(self.context.path, self.job).relative_to(self.context.path)} (read it first; update it with update_plan)."
            )
        if self.repos:
            where.append(
                f"Repos, checked out on the team branch {record.branch}: " + ", ".join(f"repos/{n}" for n in self.repos) + ". "
                "Changes you commit there are pushed at the end of your turn."
            )
        return head + "\n\n" + "\n".join(where)
