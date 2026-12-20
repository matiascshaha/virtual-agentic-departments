"""The worker runner: pulls one task at a time from its role's queue and runs it (R20).

Per task: take the agent's lock, read the task from the records (R48), clone the repos fresh
onto the team branch (R15), resume the agent's session (R32), run the harness under a dollar
cap and a timeout (R4, R35), push leftover work, save the result, then send it where its
route says (R21), by default back to the agent that assigned it. Transient failures are retried with backoff; once retries run
out, the failure goes to the assigning manager with what was tried (R35).
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..backends.base import Delivery
from ..department.config import AgentSpec
from ..department.routing import resolve_route
from ..git import Git, GitError, bring_up_to_date, clone, git_env, install_commit_checks, push_work
from ..harness.base import HarnessRequest, HarnessResult
from ..messages.envelope import Envelope, new_id
from ..messages.naming import token
from ..records.base import PERSON, Agent, Lock, LockLost, Task
from ..records.sessions import AgentSession
from .code_review import ROUNDS, fix_prompt, for_the_manager, review_change, starting_points
from .heartbeat import while_locked
from .mail import acknowledge_mail, new_mail
from .shared import Outcome, Runtime, Turn, log, run_agent, system_prompt
from .tools import worker_tools

FINAL_ERRORS = ("budget",)  # errors a retry would only repeat


def backoff(attempt: int, base: float = 5.0) -> float:
    return min(base * 2 ** max(attempt - 1, 0), 60.0)


async def checkout_repos(rt: Runtime, names: list[str], dest: Path, agent: str, branch: str | None, base: str | None) -> dict[str, Git]:
    repos: dict[str, Git] = {}
    for name in names:
        repo = rt.project.repo(name)
        if repo is None:
            continue
        git = await clone(repo, dest / name, agent)
        if branch:
            await git.checkout_team_branch(branch, base or repo.branch)
        await install_commit_checks(git)
        repos[name] = git
    return repos


@dataclass
class Work:
    """One task, the agent this machine is while it does it, and that agent's lock."""

    me: Agent
    lock: Lock
    task: Task
    manager: Agent
    repos: dict[str, Git] = field(default_factory=dict)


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

    async def handle(self, delivery: Delivery) -> None:
        rt, records = self.rt, self.rt.records
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            log.error("%s: dropping a message that is not a valid envelope", self.role)
            await delivery.ack()
            return
        me = await records.get_agent(env.agent_id or "")
        if me is None or await records.get_task(env.task_id or "") is None:
            log.error("%s: dropping a message about task %s, which is not in the records", self.role, env.task_id)
            await delivery.ack()
            return
        lock = await records.take(me.id, rt.copy_id)
        if lock is None:
            await delivery.nak(delay=5.0)  # another copy is this agent now; try later
            return
        work = Work(me, lock, await records.get_task(env.task_id), await records.get_agent(me.manager_id))
        workspace = rt.workdir / "tasks" / f"{token(work.task.id)}-{rt.copy_id[-6:]}"
        is_mine = True
        try:
            if work.task.is_finished:  # sent twice, or the copy that did it crashed before it told the manager
                await self.tell(me, work.task)
                await delivery.ack()
                return
            await records.begin(lock, work.task.id)
            await rt.agent_event("started", me, work.task.id)
            try:
                async with while_locked(rt, lock, delivery):
                    result, outcome, push_note = await self.execute(work, workspace)
            except GitError as e:
                result, outcome, push_note = HarnessResult(text="", is_error=True, error=str(e)), None, ""
            await self.settle(delivery, work, result, outcome, push_note)
        except LockLost as e:
            is_mine = False
            log.warning("%s: %s; its result is dropped", self.role, e)
            await delivery.nak(delay=5.0)
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
            if is_mine:  # the mailbox first: once the lock is free, another copy may already be reading it
                await rt.backend.bus.delete_consumer(rt.names.mailbox(me.id), rt.names.mailbox_consumer(me.id))
                await records.release(lock)

    async def execute(self, work: Work, workspace: Path) -> tuple[HarnessResult, Outcome | None, str]:
        rt, header, me, task = self.rt, self.agent.header, work.me, work.task
        workspace.mkdir(parents=True, exist_ok=True)
        library = [rt.project.shared_library] if rt.project.shared_library else []
        wanted = list(dict.fromkeys(header.repos + list(task.details.get("repos") or []) + library))
        repos = await checkout_repos(rt, wanted, workspace / "repos", self.role, me.branch, me.base_branch)
        work.repos = repos
        if "from" in task.details and work.manager.status == "done":  # the team branch was merged, and its base has moved on since
            for name, git in repos.items():
                if note := await bring_up_to_date(git, me.branch, me.base_branch or rt.project.repo(name).branch):
                    log.warning("%s: %s: %s", me.id, name, note)
        context = None
        if rt.project.context_repo and rt.project.repo(rt.project.context_repo):
            context = await clone(rt.project.repo(rt.project.context_repo), workspace / "context", self.role)
        turn = Turn(rt=rt, agent=self.agent, me=me, lock=work.lock, workspace=workspace, repos=repos, context=context)
        start = await starting_points(repos)
        session = AgentSession(rt.records, work.lock)
        request = HarnessRequest(
            agent=self.agent,
            system_prompt=system_prompt(rt, self.agent),
            prompt=self.prompt(work, repos),
            cwd=workspace,
            session_id=session.id,
            resume=await session.exists(),
            session=session,
            tools=worker_tools(turn),
            max_budget_usd=header.max_budget_usd,
            timeout_s=header.timeout_minutes * 60,
            env=git_env(self.role),
            skills=rt.skills_of(self.role),
            new_mail=lambda: new_mail(turn),
        )
        result = await run_agent(turn, request, task.id)
        result = await self.review_until_it_passes(turn, request, task, start, result)
        push_note = ""
        if not result.is_error:
            push_note = await self.push_leftovers(repos, work)
        if context is not None and not result.is_error and await context.commit_all(f"{me.label}: {task.id} context"):
            pushed = await context.push(rt.project.repo(rt.project.context_repo).branch)
            if not pushed.ok:
                push_note += f"\nCould not push the context repo: {pushed.output.strip()[-500:]}"
        if not result.is_error:
            await acknowledge_mail(turn)
        return result, turn.outcome, push_note.strip()

    async def review_until_it_passes(
        self, turn: Turn, request: HarnessRequest, task: Task, start: dict[str, str], result: HarnessResult
    ) -> HarnessResult:
        """Review a change that is done, and give the worker what blocks it, until it passes or ROUNDS reviews have not (R50)."""
        review, reviews, spent = None, 0, result.cost_usd
        while not result.is_error and (turn.outcome is None or turn.outcome.status == "done"):
            review = await review_change(turn, task, start, review.verdict.problems if review and review.verdict else [])
            if review is None or review.verdict is None:
                break
            reviews += 1
            if review.passed or reviews == ROUNDS:
                break
            turn.outcome = None
            request = replace(request, prompt=fix_prompt(review, reviews), resume=True)
            result = await run_agent(turn, request, task.id)
            spent = None if spent is None or result.cost_usd is None else spent + result.cost_usd
        if result.is_error or review is None:
            return result
        outcome = turn.outcome or Outcome("done", result.text or "(no summary)")
        status = "blocked" if reviews == ROUNDS and not review.passed else outcome.status
        turn.outcome = Outcome(status, outcome.summary + for_the_manager(review, reviews))
        return replace(result, cost_usd=spent)

    async def push_leftovers(self, repos: dict[str, Git], work: Work) -> str:
        notes, me = [], work.me
        for name, git in repos.items():
            base = me.base_branch or self.rt.project.repo(name).branch
            note = await push_work(git, me.branch, base, f"{me.label}: {work.task.id} (work left uncommitted at the end of the task)")
            if note:
                notes.append(f"{name}: {note}")
        return "\n".join(notes)

    def prompt(self, work: Work, repos: dict[str, Git]) -> str:
        me, task, manager = work.me, work.task, work.manager
        lines = []
        if sender := task.details.get("from"):
            lines.append(f"{'The person' if sender == PERSON else f'Agent {sender}'} wrote to you:\n\n{task.instructions}")
            lines.append(
                "You had finished your earlier work, and this is a new task. Make the change, or answer the question, and call finish_task "
                "with the answer or with what you changed."
                + (" Whoever wrote to you gets that summary." if task.details.get("answer_to") else " Nobody waits for an answer.")
            )
        elif task.details.get("kind") == "question":
            lines.append(f"Message from {manager.role} (agent {manager.id}) about request {me.request_id}:\n\n{task.instructions}")
            lines.append("Answer it with finish_task(status='done', summary=<your answer>).")
        else:
            lines.append(f"Task {task.id} from {manager.role} for request {me.request_id}:\n\n{task.instructions}")
        if task.details.get("criteria"):
            lines.append("Success criteria:\n" + "\n".join(f"- {c}" for c in task.details["criteria"]))
        lines.append(f"Team branch: {me.branch}, checked out in each repo under repos/ ({', '.join(repos) or 'none'}).")
        if self.rt.project.context_repo:
            lines.append(f"Context (requirements, specs, plans) is in context/{token(me.request_id)}/.")
        lines.append(f"Your agent id: {me.id}. Your manager's agent id: {manager.id}.")
        return "\n\n".join(lines)

    async def settle(self, delivery: Delivery, work: Work, result: HarnessResult, outcome: Outcome | None, push_note: str) -> None:
        if result.is_error:
            await self.fail_or_retry(delivery, work, result)
            return
        outcome = outcome or Outcome("done", result.text or "(no summary)")
        summary = outcome.summary + (f"\n\nNote: {push_note}" if push_note else "")
        await self.deliver(work, outcome.status, summary)
        await delivery.ack()
        await self.rt.agent_event(outcome.status, work.me, work.task.id, outcome.summary, result.cost_usd or 0.0)

    async def deliver(self, work: Work, status: str, summary: str, details: dict | None = None) -> None:
        """Save the result, then send it where its route says; by default back to the agent that assigned the task."""
        me, details, following = work.me, details or {}, None
        is_message = "from" in work.task.details  # then the result goes to who wrote it, not along a route
        tell = await self.rt.results(me, work.task, status, summary, work.repos) if is_message else []
        target = None if is_message else resolve_route(self.rt.registry.routes, self.role, status)
        if target is not None and target != work.manager.role:
            agent = replace(me, id=new_id(target), role=target)
            task = Task(agent.id, f"Result from {self.role} (task {work.task.id}, {status}):\n\n{summary}")
            following = (agent, task)
            details["routed"] = {"role": target, "agent_id": agent.id, "task_id": task.id}
        to_send = await self.rt.records.report(
            work.lock, work.task.id, status, summary, finished=True, agent_status=status, details=details, following=following, tell=tell
        )
        for item in to_send:
            await self.rt.send_saved(item)
        await self.tell(me, await self.rt.records.get_task(work.task.id))

    async def tell(self, me: Agent, task: Task) -> None:
        if "from" in task.details:
            return  # its result was saved as messages, and those go out later by themselves
        await self.rt.report_back(me, task)
        if routed := task.details.get("routed"):
            following = await self.rt.records.get_task(routed["task_id"])
            if not following.is_sent:
                await self.rt.send_task(following)

    async def fail_or_retry(self, delivery: Delivery, work: Work, result: HarnessResult) -> None:
        attempts = delivery.num_delivered
        error = result.error or "unknown error"
        final = any(word in error.lower() for word in FINAL_ERRORS)
        if not final and attempts <= self.agent.header.retries:
            log.warning("%s: %s failed (attempt %d): %s; retrying", self.role, work.task.id, attempts, error)
            await delivery.nak(delay=backoff(attempts, self.rt.retry_base))
            return
        failure = {
            "tried": f"{attempts} attempt(s) by {self.role}",
            "failed": error,
            "next_step": "raise the budget or split the task" if final else "retry with more context, reassign, or re-split the task",
        }
        await self.deliver(work, "blocked", f"Task failed: {error}", {"failure": failure})
        await delivery.ack()
        await self.rt.agent_event("failed", work.me, work.task.id, error, result.cost_usd or 0.0)
