"""The worker runner: pulls one task at a time from its role's queue and runs it (R20).

Per task: take the job's lease, clone the repos fresh onto the team branch (R15), resume
the job's session (R32), run the harness under a dollar cap and a timeout (R4, R35),
push leftover work, then send the result where its route says (R21), by default back to
the job that assigned it. Transient failures are retried with backoff; once retries run
out, the failure goes to the assigning manager with what was tried (R35).
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from pathlib import Path

from .backends.base import Delivery
from .commons import CommonsError
from .config import AgentSpec
from .envelope import Envelope, Event
from .harness.base import HarnessRequest, HarnessResult
from .naming import JobKey, token
from .routing import resolve_route
from .runtime import Outcome, Runtime, Turn, log, system_prompt
from .tools import worker_tools
from .workspace import Git, GitError, clone, git_env

FINAL_ERRORS = ("budget",)  # errors a retry would only repeat


def backoff(attempt: int, base: float = 5.0) -> float:
    return min(base * 2 ** max(attempt - 1, 0), 60.0)


@contextlib.asynccontextmanager
async def heartbeat(rt: Runtime, delivery: Delivery | None, lease_key: str | None):
    """Keep the message from being redelivered and the lease from expiring while working."""
    lost = asyncio.Event()

    async def beat() -> None:
        while True:
            await asyncio.sleep(rt.renew_every)
            if delivery is not None:
                with contextlib.suppress(Exception):
                    await delivery.in_progress()
            if lease_key is not None and not await rt.backend.leases.renew(lease_key, rt.copy_id):
                log.warning("lost lease %s", lease_key)
                lost.set()

    task = asyncio.create_task(beat())
    try:
        yield lost
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def checkout_repos(rt: Runtime, names: list[str], dest: Path, agent: str, branch: str | None, base: str | None) -> dict[str, Git]:
    repos: dict[str, Git] = {}
    for name in names:
        repo = rt.project.repo(name)
        if repo is None:
            continue
        git = await clone(repo, dest / name, agent)
        if branch:
            await git.checkout_team_branch(branch, base or repo.branch)
        repos[name] = git
    return repos


class WorkerRunner:
    def __init__(self, rt: Runtime, agent: AgentSpec):
        self.rt, self.agent = rt, agent

    @property
    def role(self) -> str:
        return self.agent.name

    async def run_forever(self, stop: asyncio.Event) -> None:
        names = self.rt.names
        subject, durable = names.tasks(self.role), names.role_consumer(self.role)
        while not stop.is_set():
            try:
                delivery = await self.rt.backend.bus.pull(subject, durable, self.rt.poll_timeout)
                if delivery is not None:
                    await self.handle(delivery)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: unexpected error; continuing", self.role)
                await asyncio.sleep(1)

    def job_for(self, env: Envelope) -> JobKey:
        label = env.payload.get("worker") or ""
        agent = f"{self.role}.{token(label)}" if label else self.role
        return JobKey(env.request_id, env.scope or "main", agent)

    async def handle(self, delivery: Delivery) -> None:
        rt = self.rt
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            log.error("%s: dropping a message that is not a valid envelope", self.role)
            await delivery.ack()
            return
        job = self.job_for(env)
        lease_key = str(job)
        if not await rt.backend.leases.acquire(lease_key, rt.copy_id):
            await delivery.nak(delay=5.0)  # another copy is working on this job; try later
            return
        workspace = rt.workdir / "tasks" / f"{token(env.task_id or env.id)}-{rt.copy_id[-6:]}"
        try:
            await rt.event(
                Event(type="started", agent=self.role, job=str(job), request_id=env.request_id, task_id=env.task_id, copy_id=rt.copy_id)
            )
            async with heartbeat(rt, delivery, lease_key):
                result, outcome, push_note = await self.execute(env, job, workspace)
            await self.settle(delivery, env, job, result, outcome, push_note)
        except (GitError, CommonsError) as e:
            await self.fail_or_retry(delivery, env, job, HarnessResult(text="", is_error=True, error=str(e)))
        finally:
            await rt.backend.leases.release(lease_key, rt.copy_id)
            await rt.backend.bus.delete_consumer(rt.names.mailbox(job), rt.names.mailbox_consumer(job))
            shutil.rmtree(workspace, ignore_errors=True)

    async def execute(self, env: Envelope, job: JobKey, workspace: Path) -> tuple[HarnessResult, Outcome | None, str]:
        rt, header = self.rt, self.agent.header
        workspace.mkdir(parents=True, exist_ok=True)
        library = [rt.project.shared_library] if rt.project.shared_library else []
        wanted = list(dict.fromkeys(header.repos + list(env.payload.get("repos") or []) + library))
        repos = await checkout_repos(rt, wanted, workspace / "repos", self.role, env.branch, env.payload.get("base_branch"))
        context = None
        if rt.project.context_repo and rt.project.repo(rt.project.context_repo):
            context = await clone(rt.project.repo(rt.project.context_repo), workspace / "context", self.role)
        turn = Turn(rt=rt, agent=self.agent, job=job, env=env, workspace=workspace, repos=repos, context=context)
        resume = await rt.sessions.exists(job.session_id)
        plugins = await rt.commons_plugins(self.agent)
        request = HarnessRequest(
            agent=self.agent,
            system_prompt=system_prompt(rt, self.agent),
            prompt=self.prompt(env, job, repos),
            cwd=workspace,
            session_id=job.session_id,
            resume=resume,
            tools=worker_tools(turn),
            max_budget_usd=header.max_budget_usd,
            timeout_s=header.timeout_minutes * 60,
            env=git_env(self.role),
            plugins=plugins,
        )
        result = await rt.harness.run(request)
        push_note = ""
        if env.branch and not result.is_error:
            push_note = await self.push_leftovers(repos, env, job)
        if context is not None and not result.is_error and await context.commit_all(f"{job.agent}: {env.task_id} context"):
            pushed = await context.push(rt.project.repo(rt.project.context_repo).branch)
            if not pushed.ok:
                push_note += f"\nCould not push the context repo: {pushed.output.strip()[-500:]}"
        return result, turn.outcome, push_note.strip()

    async def push_leftovers(self, repos: dict[str, Git], env: Envelope, job: JobKey) -> str:
        notes = []
        for name, git in repos.items():
            await git.commit_all(f"{job.agent}: {env.task_id} (work left uncommitted at the end of the task)")
            # Compare with the team branch if it exists, else with the base: a repo the worker
            # did not change gets no team branch.
            base = env.payload.get("base_branch") or self.rt.project.repo(name).branch
            upstream = env.branch if await git.remote_branch_exists(env.branch) else base
            ahead = await git("rev-list", "--count", f"origin/{upstream}..HEAD", check=False)
            if not ahead.ok or ahead.output.strip() not in ("", "0"):
                pushed = await git.push(env.branch)
                if not pushed.ok:
                    notes.append(f"Could not push {name} to {env.branch}: {pushed.output.strip()[-500:]}")
        return "\n".join(notes)

    def prompt(self, env: Envelope, job: JobKey, repos: dict[str, Git]) -> str:
        p = env.payload
        lines = []
        if p.get("kind") == "message":
            lines.append(f"Message from {env.from_} (job {env.reply_to}) about request {env.request_id}:\n\n{p.get('input', '')}")
            lines.append("Answer it with finish_task(status='done', summary=<your answer>).")
        else:
            lines.append(f"Task {env.task_id} from {env.from_} for request {env.request_id}, scope {job.scope}:\n\n{p.get('input', '')}")
        if p.get("criteria"):
            lines.append("Success criteria:\n" + "\n".join(f"- {c}" for c in p["criteria"]))
        if env.branch:
            lines.append(f"Team branch: {env.branch}, checked out in each repo under repos/ ({', '.join(repos) or 'none'}).")
        if self.rt.project.context_repo:
            lines.append(f"Context (requirements, specs, plans) is in context/{token(env.request_id)}/.")
        lines.append(f"Your job address: {job}. Your manager's job address: {env.reply_to}.")
        return "\n\n".join(lines)

    async def settle(
        self, delivery: Delivery, env: Envelope, job: JobKey, result: HarnessResult, outcome: Outcome | None, push_note: str
    ) -> None:
        if result.is_error:
            await self.fail_or_retry(delivery, env, job, result)
            return
        outcome = outcome or Outcome("done", result.text or "(no summary)")
        summary = outcome.summary + (f"\n\nNote: {push_note}" if push_note else "")
        await self.deliver(env, job, outcome.status, summary)
        await delivery.ack()
        await self.rt.event(
            Event(
                type=outcome.status,
                agent=self.role,
                job=str(job),
                request_id=env.request_id,
                task_id=env.task_id,
                copy_id=self.rt.copy_id,
                cost_usd=result.cost_usd,
                summary=outcome.summary[:300],
            )
        )

    async def deliver(self, env: Envelope, job: JobKey, status: str, summary: str, extra: dict | None = None) -> None:
        """Send the result where its route says; by default back to the job that assigned it."""
        rt = self.rt
        target = resolve_route(rt.registry.routes, self.role, status)
        parent_role = JobKey.parse(env.reply_to).role if env.reply_to else None
        payload = {"summary": summary, "job": str(job), **(extra or {})}
        if target is None or target == parent_role or env.reply_to is None:
            reply = Envelope(
                type=f"task.{status}",
                request_id=env.request_id,
                task_id=env.task_id,
                from_=self.role,
                to=parent_role or "human",
                scope=env.scope,
                branch=env.branch,
                depth=env.depth,
                payload=payload,
            )
            if env.reply_to:
                await rt.send_to_job(env.reply_to, reply)
            else:
                await rt.send(rt.names.humans_outbox, reply)
            return
        forward = Envelope(
            type="task.assigned",
            request_id=env.request_id,
            task_id=env.task_id,
            from_=self.role,
            to=target,
            reply_to=env.reply_to,
            scope=env.scope,
            branch=env.branch,
            depth=env.depth,
            payload={
                "input": f"Result from {self.role} (task {env.task_id}, {status}):\n\n{summary}",
                "kind": "task",
                "base_branch": env.payload.get("base_branch"),
            },
        )
        await rt.send(rt.names.tasks(target), forward)
        note = Envelope(
            type=f"task.{status}",
            request_id=env.request_id,
            task_id=env.task_id,
            from_=self.role,
            to=parent_role or "human",
            scope=env.scope,
            branch=env.branch,
            payload={**payload, "routed_to": target},
        )
        await rt.send_to_job(env.reply_to, note)

    async def fail_or_retry(self, delivery: Delivery, env: Envelope, job: JobKey, result: HarnessResult) -> None:
        rt, attempts = self.rt, delivery.num_delivered
        error = result.error or "unknown error"
        final = any(word in error.lower() for word in FINAL_ERRORS)
        if not final and attempts <= self.agent.header.retries:
            log.warning("%s: %s failed (attempt %d): %s; retrying", self.role, env.task_id, attempts, error)
            await delivery.nak(delay=backoff(attempts, rt.retry_base))
            return
        failure = {
            "tried": f"{attempts} attempt(s) by {self.role}",
            "failed": error,
            "next_step": "raise the budget or split the task" if final else "retry with more context, reassign, or re-split the task",
        }
        summary = f"Task failed: {error}"
        await self.deliver(env, job, "blocked", summary, extra={"failure": failure})
        await delivery.ack()
        await rt.event(
            Event(
                type="failed",
                agent=self.role,
                job=str(job),
                request_id=env.request_id,
                task_id=env.task_id,
                copy_id=rt.copy_id,
                cost_usd=result.cost_usd,
                summary=error[:300],
            )
        )
