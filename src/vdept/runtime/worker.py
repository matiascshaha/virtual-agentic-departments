"""The worker runner: pulls one task at a time from its role's queue and runs it (R20).

Per task: take the agent's lock, read the task from the records (R48), clone the repos fresh
onto the agent's own branch (R15, R51), resume the agent's session (R32), run the harness under a dollar
cap and a timeout (R4, R35), check and review the change, open its pull request, save the result, then send it where its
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
from ..git import Git, GitError, clone, git_env
from ..github import GitHubError
from ..harness.base import HarnessRequest, HarnessResult
from ..messages.envelope import Envelope, new_id
from ..messages.naming import token
from ..records.base import GITHUB, PERSON, STOPPED, Agent, Lock, LockLost, Task
from ..records.describe import first_line
from ..records.sessions import AgentSession
from .attached import bring_files
from .daily_limit import is_held
from .gate import not_handed_in, starting_points, until_it_passes
from .heartbeat import while_locked
from .mail import acknowledge_mail, new_mail
from .pauses import run_through_limits, save_work
from .pull_requests import hand_in, open_pulls, push_unfinished
from .repos import checkout_repos, refresh
from .shared import UNWATCHED, Outcome, Runtime, Turn, log, system_prompt
from .stopping import Stopped, end_run, until_stopped
from .tools import worker_tools
from .unpushed import put_back

FINAL_ERRORS = ("budget",)  # errors a retry would only repeat


def backoff(attempt: int, base: float = 5.0) -> float:
    return min(base * 2 ** max(attempt - 1, 0), 60.0)


async def without_gone(rt: Runtime, task: Task, wanted: list[str], needed: list[str]) -> list[str]:
    """The repos to check out, of an organization as it is now. An agent that goes on after it had finished gets the repos of all its
    earlier tasks, and one of those may be gone. Any other repo that is missing is a mistake, or not there yet."""
    if not rt.project.github_org:
        return wanted
    is_new = await refresh(rt)
    gone = [name for name in wanted if name not in rt.repos]
    if gone and not (is_new and "from" in task.details and not set(gone) & set(needed)):
        raise GitError(
            f"github.com/{rt.project.github_org} has no repo {', '.join(gone)} that VD can use"
            + ("" if is_new else ", or it is new: GitHub does not answer")
        )
    return [name for name in wanted if name not in gone]


@dataclass
class Work:
    """One task, the agent this machine is while it does it, and that agent's lock."""

    me: Agent
    lock: Lock
    task: Task
    manager: Agent
    merged: list[str] = field(default_factory=list)  # the repos whose change is on main already
    turn: Turn | None = None  # once its workspace is ready
    gone: list[str] = field(default_factory=list)  # repos of its earlier tasks that the project no longer has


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
        stop = await records.stopped(me.request_id)  # before the task is read: a stop after this cuts the work off
        if stop.is_stopped:
            await records.stop(
                me.request_id, rt.registry.managers(), is_late=True
            )  # a manager can have given out this task just before it stopped
        task = await records.get_task(env.task_id)
        if not task.is_finished and await is_held(rt, me.request_id):
            await records.hold_task(task.id)  # first, so that it is never nowhere. Not nak: that would count as a try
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
            begun = await records.start_task(lock, work.task.id, rt.registry.limits.max_agents)
            if begun is None:  # it is not this task's turn yet (R64)
                await delivery.nak(delay=rt.place_every)
                return
            work.task = begun
            await rt.agent_event("started", me, work.task.id)
            try:
                async with while_locked(rt, lock, delivery):
                    try:
                        async with until_stopped(rt, me.request_id, stop):
                            result, outcome = await self.execute(work, workspace)
                    except Stopped:
                        await self.cut_off(work)
                        await delivery.ack()
                        return
            except GitError as e:
                result, outcome = HarnessResult(text="", is_error=True, error=str(e)), None
            await self.settle(delivery, work, result, outcome)
        except LockLost as e:
            is_mine = False
            log.warning("%s: %s; its result is dropped", self.role, e)
            await delivery.nak(delay=5.0)
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
            if is_mine:  # the mailbox first: once the lock is free, another copy may already be reading it
                try:
                    await rt.backend.bus.delete_consumer(rt.names.mailbox(me.id), rt.names.mailbox_consumer(me.id))
                finally:
                    await records.release(lock)

    async def execute(self, work: Work, workspace: Path) -> tuple[HarnessResult, Outcome | None]:
        rt, header, me, task = self.rt, self.agent.header, work.me, work.task
        workspace.mkdir(parents=True, exist_ok=True)
        library = [rt.project.shared_library] if rt.project.shared_library else []
        asked = list(dict.fromkeys(header.repos + list(task.details.get("repos") or []) + library))
        wanted = await without_gone(rt, task, asked, header.repos + library)
        work.gone = [name for name in asked if name not in wanted]
        repos = await checkout_repos(rt, wanted, workspace / "repos", me)
        context = None
        if rt.project.context_repo:
            context = await clone(rt.repo(rt.project.context_repo), workspace / "context", self.role)
        turn = Turn(
            rt=rt,
            agent=self.agent,
            me=me,
            lock=work.lock,
            workspace=workspace,
            repos=repos,
            context=context,
            plan_branch=work.manager.branch,
            task=task,
        )
        work.turn = turn
        turn.start = await starting_points(turn)
        is_back = await put_back(turn)
        session = AgentSession(rt.records, work.lock)
        request = HarnessRequest(
            agent=await rt.as_asked(self.agent, me.request_id),
            system_prompt=system_prompt(rt, self.agent),
            prompt=await self.prompt(work, repos, is_back, await bring_files(rt, me.request_id, workspace)),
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
        result = await run_through_limits(turn, request, task.id)
        result = await until_it_passes(turn, request, result)
        if result.is_error:
            return result, turn.outcome
        await self.deliver_changes(turn, work, result)
        if context is not None and await context.commit_all(f"{me.label}: {task.id} context"):
            pushed = await context.push(rt.repo(rt.project.context_repo).branch)
            if not pushed.ok:
                turn.outcome.summary += f"\n\nNote: could not push the context repo: {pushed.output.strip()[-500:]}"
        await acknowledge_mail(turn)
        return result, turn.outcome

    async def cut_off(self, work: Work) -> None:
        """The person stopped the request. The records have ended the task already, and here its work so far is pushed."""
        if work.turn:
            await end_run(work.turn)
            await save_work(work.turn, "work so far, when the person stopped it")
        await self.rt.agent_event("blocked", work.me, work.task.id, STOPPED)

    async def deliver_changes(self, turn: Turn, work: Work, result: HarnessResult) -> None:
        """Open a pull request for each change that passed, keep the rest on its branch, and say in the report what happened."""
        me, task = work.me, work.task
        outcome = turn.outcome = turn.outcome or Outcome("done", result.text or "(no summary)")
        title, notes, failed = outcome.title or me.name or first_line(outcome.summary, 70), [], []
        left = []
        for name, git in turn.repos.items():
            try:
                if name in turn.passed:
                    note, is_merged = await hand_in(self.rt, work.lock, git, me, name, title, outcome.summary)
                    notes.append(f"- {note}")
                    work.merged += [name] if is_merged else []
                else:
                    await push_unfinished(self.rt, work.lock, git, me, name, f"{me.label}: {task.id} (work that is not finished)")
                    if outcome.status == "done" and await not_handed_in(turn, name):
                        left.append(f"- repos/{name}: {me.branch} has work that is not handed in")
            except (GitError, GitHubError) as e:
                failed.append(f"- repos/{name}: {e}")
        if notes:
            outcome.summary += "\n\nWhere the change is now:\n" + "\n".join(notes)
        if left:
            outcome.summary += (
                "\n\nEarlier work of this agent has not passed its checks and the code review, and has no pull request with it:\n"
                + "\n".join(left)
                + "\nIf it is needed, give the agent a task to finish it."
            )
        if failed:
            outcome.status = "blocked"
            outcome.summary += f"\n\nThe work on {me.branch} could not be delivered:\n" + "\n".join(failed)

    async def prompt(self, work: Work, repos: dict[str, Git], is_back: list[str], attached: str) -> str:
        me, task, manager = work.me, work.task, work.manager
        lines = []
        if task.details.get("from") == GITHUB:
            lines.append(task.instructions)
            lines.append("You had finished your earlier work, and this is a new task. Call finish_task with what you changed.")
        elif sender := task.details.get("from"):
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
        if task.tries > 1 or "started_from" in task.details:
            places = ", ".join(f"repos/{name}" for name in is_back)
            gone = (
                f"Your work in {places} was put back as it was at most a minute before that, with what you had not committed. What else you "
                if is_back
                else "What you "
            )
            lines.append(
                f"You started on this task before, and were cut off. This workspace is new. {gone}had not pushed is gone, in repos/ and in "
                "context/, also where you remember making the change. See what is on your branch, and `git status`, before you go on."
            )
        if files := task.details.get("files"):
            lines.append(
                f"The files of this task: {', '.join(files)}. No other worker is in them while you work, and others may be in the rest. Ask "
                "your manager with send_message before you change anything else."
            )
        lines.append(
            f"Your branch: {me.branch}, checked out in each repo under repos/ ({', '.join(repos) or 'none'}). Commit your work there. When "
            "you finish as done, the runner checks and reviews it, pushes it and opens its pull request."
        )
        if attached:
            lines.append(attached)
        if work.gone:
            lines.append(f"These repos of your earlier work are not in the project any more: {', '.join(work.gone)}.")
        if pulls := await open_pulls(self.rt, me.request_id, me.id):
            lines.append(
                "Your open pull requests, which get what you commit now:\n" + "\n".join(f"- repos/{p.repo}: {p.url}" for p in pulls)
            )
        if self.rt.project.context_repo:
            lines.append(f"The plans and specs of this request are in context/{token(me.request_id)}/.")
        if await self.rt.records.started_by_itself(me.request_id):
            lines.append(UNWATCHED.format(more=""))
        lines.append(f"Your agent id: {me.id}. Your manager's agent id: {manager.id}.")
        return "\n\n".join(lines)

    async def settle(self, delivery: Delivery, work: Work, result: HarnessResult, outcome: Outcome | None) -> None:
        if result.is_error:
            await self.fail_or_retry(delivery, work, result)
            return
        await self.deliver(work, outcome.status, outcome.summary)
        await delivery.ack()
        await self.rt.agent_event(outcome.status, work.me, work.task.id, outcome.summary, result.cost_usd or 0.0)

    async def deliver(self, work: Work, status: str, summary: str, details: dict | None = None) -> None:
        """Save the result, then send it where its route says; by default back to the agent that assigned the task."""
        me, details, following = work.me, details or {}, None
        is_message = "from" in work.task.details  # then the result goes to who wrote it, not along a route
        tell = (
            await self.rt.results(me, work.task, status, summary, work.merged, work.turn.model if work.turn else "") if is_message else []
        )
        target = None if is_message else resolve_route(self.rt.registry.routes, self.role, status)
        if target is not None and target != work.manager.role:
            agent = replace(me, id=new_id(target), role=target)
            task = Task(agent.id, f"Result from {self.role} (task {work.task.id}, {status}):\n\n{summary}")
            if files := work.task.details.get("files"):
                task.details["files"] = files
            if self.rt.project.github_org:  # the next role's file cannot name them
                task.details["repos"] = work.task.details.get("repos") or []
            following = (agent, task)
            details["routed"] = {"role": target, "agent_id": agent.id, "task_id": task.id}
        to_send = await self.rt.records.report(
            work.lock, work.task.id, status, summary, finished=True, agent_status=status, details=details, following=following, tell=tell
        )
        for item in to_send:
            await self.rt.send_saved(item)
        await self.tell(me, await self.rt.records.get_task(work.task.id))

    async def tell(self, me: Agent, task: Task) -> None:
        if task.details.get("stopped"):
            return  # the manager sees it when the request goes on
        if "from" in task.details:
            return  # its result was saved as messages, and those go out later by themselves
        await self.rt.report_back(me, task)
        if routed := task.details.get("routed"):
            following = await self.rt.records.get_task(routed["task_id"])
            if not following.is_sent:
                await self.rt.send_task(following)

    async def fail_or_retry(self, delivery: Delivery, work: Work, result: HarnessResult) -> None:
        attempts = (await self.rt.records.get_task(work.task.id)).tries  # not deliveries: a task that waits for its turn has many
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
