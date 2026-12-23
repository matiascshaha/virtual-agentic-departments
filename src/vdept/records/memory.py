"""The records in memory, for tests. It behaves like the Postgres version, and the same tests check both."""

from __future__ import annotations

import time
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from .base import (
    LOCK_SECONDS,
    MAIN,
    RECENT_DAYS,
    RESEND_AFTER_SECONDS,
    Agent,
    AtWork,
    Lock,
    LockLost,
    Member,
    Message,
    Overview,
    Place,
    Pull,
    Request,
    Run,
    RunResult,
    Status,
    Task,
    TooManyOpen,
    has_place_for_task,
    has_place_for_turn,
    which_limit,
)


class MemoryRecords:
    def __init__(self, lock_seconds: float = LOCK_SECONDS):
        self.lock_seconds = lock_seconds
        self._requests: dict[str, Request] = {}
        self._finished: dict[str, datetime] = {}  # request id to time
        self._conversations: dict[str, str] = {}  # conversation to its newest request id
        self._sent_from: dict[str, str] = {}  # request id to its conversation
        self._runs: dict[str, Run] = {}
        self._messages: dict[str, Message] = {}
        self._pulls: dict[str, Pull] = {}
        self._looked: dict[str, float] = {}  # a pull request's url to when it was last looked at
        self._agents: dict[str, Agent] = {}
        self._tasks: dict[str, Task] = {}
        self._created: dict[str, float] = {}  # task or message id to time
        self._locks: dict[str, tuple[int, float]] = {}  # agent id to lock number and when it runs out
        self._places: dict[str, Place] = {}  # agent id to its place
        self._limit: tuple[float, float] | None = None  # until when all agents pause, and the reset the person was told about
        self._sessions: dict[tuple[str, str], list[dict[str, Any]]] = {}  # agent id and part to entries

    def _is_locked(self, agent_id: str) -> bool:
        return self._locks.get(agent_id, (0, 0.0))[1] > time.monotonic()

    def _check(self, lock: Lock) -> Agent:
        number, until = self._locks.get(lock.agent_id, (0, 0.0))
        if number != lock.number or until == 0.0:
            raise LockLost(lock)
        return self._agents[lock.agent_id]

    def _tasks_of(self, agent_id: str) -> list[Task]:
        return [task for task in self._tasks.values() if task.agent_id == agent_id]

    def _set_request(self, agent: Agent, status: str) -> None:
        if agent.manager_id is None:
            self._requests[agent.request_id].status = status
            self._finished.pop(agent.request_id, None)
            if status == "done":
                self._finished[agent.request_id] = datetime.now(UTC)

    def _add(self, agent: Agent, task: Task) -> None:
        self._agents.setdefault(agent.id, replace(agent, status="waiting", failed_starts=0, machine=None))
        self._tasks[task.id] = deepcopy(task)
        self._created[task.id] = time.monotonic()

    async def create_request(self, text: str, manager: Agent, task: Task, conversation: str | None = None) -> None:
        self._requests[manager.request_id] = Request(manager.request_id, text, "working")
        if conversation:
            self._conversations[conversation] = manager.request_id
            self._sent_from[manager.request_id] = conversation
        self._add(manager, task)

    async def latest_request(self, conversation: str) -> str | None:
        return self._conversations.get(conversation)

    async def conversation(self, request_id: str) -> str | None:
        return self._sent_from.get(request_id)

    async def first_manager(self, request_id: str) -> Agent | None:
        first = [agent.id for agent in self._agents.values() if agent.request_id == request_id and agent.manager_id is None]
        return await self.get_agent(first[0]) if first else None

    async def get_agent(self, agent_id: str) -> Agent | None:
        agent = self._agents.get(agent_id)
        return agent and replace(agent, machine=agent.machine if self._is_locked(agent_id) else None)

    async def get_task(self, task_id: str) -> Task | None:
        return deepcopy(self._tasks.get(task_id))

    async def request_status(self, request_id: str) -> str | None:
        request = self._requests.get(request_id)
        return request and request.status

    async def latest_task(self, agent_id: str) -> Task | None:
        tasks = self._tasks_of(agent_id)
        return deepcopy(tasks[-1]) if tasks else None

    async def team(self, manager_id: str) -> list[Member]:
        return [await self._member(agent) for agent in self._agents.values() if agent.manager_id == manager_id]

    async def _member(self, agent: Agent) -> Member:
        tasks = self._tasks_of(agent.id)
        is_open = any(not task.is_finished for task in tasks)
        runs = [self._seen_now(run) for run in self._runs.values() if run.agent_id == agent.id]
        return Member(await self.get_agent(agent.id), deepcopy(tasks[-1]), is_open, runs)

    def _seen_now(self, run: Run) -> Run:
        return replace(run, seconds=run.seconds if run.result else (datetime.now(UTC) - run.started_at).total_seconds())

    async def overview(self, request_id: str | None = None) -> Overview:
        since = datetime.now(UTC) - timedelta(days=RECENT_DAYS)
        if request_id is None:
            requests = [r for r in self._requests.values() if self._finished.get(r.id, datetime.now(UTC)) > since]
        else:
            requests = [r for r in self._requests.values() if r.id == request_id]
        ids = {r.id for r in requests}
        members = [await self._member(agent) for agent in self._agents.values() if agent.request_id in ids]
        open_pulls = [p for r in requests for p in await self.pulls(r.id) if p.status == "open"]
        return Overview([replace(r) for r in reversed(requests)], members, open_pulls, max(await self.pause_ends_in() or 0.0, 0.0))

    async def unfinished(self, role: str) -> list[str]:
        return [a.id for a in self._agents.values() if a.role == role and a.status != "done" and not self._is_locked(a.id)]

    async def unsent(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Task]:
        before = time.monotonic() - older_than
        return [deepcopy(task) for task in self._tasks.values() if not task.is_sent and self._created[task.id] <= before]

    async def mark_sent(self, task_id: str) -> None:
        self._tasks[task_id].is_sent = True

    async def unsent_messages(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Message]:
        before = time.monotonic() - older_than
        return [replace(m) for m in self._messages.values() if not m.is_sent and self._created[m.id] <= before]

    async def mark_message_sent(self, message_id: str) -> None:
        self._messages[message_id].is_sent = True

    async def get_message(self, message_id: str) -> Message | None:
        message = self._messages.get(message_id)
        return message and replace(message)

    async def add_message(self, message: Message, lock: Lock | None = None) -> Task | Message:
        if lock:
            self._check(lock)
        return self._deliver(message)

    def _has_open_task(self, agent_id: str) -> bool:
        return any(not task.is_finished for task in self._tasks_of(agent_id))

    def _deliver(self, message: Message) -> Task | Message:
        self._messages[message.id] = replace(message, created_at=datetime.now(UTC))
        self._created[message.id] = time.monotonic()
        agent = self._agents.get(message.recipient)
        # A manager without an open task that is still "working" is about to close, and finds the message then.
        if agent is None or agent.status == "working" or self._has_open_task(agent.id):
            return message
        return self._make_task(message)

    def _task_from_mail(self, agent_id: str) -> Task | None:
        unread = [m for m in self._messages.values() if m.recipient == agent_id and not m.is_read]
        return self._make_task(unread[0]) if unread and not self._has_open_task(agent_id) else None

    def _make_task(self, message: Message) -> Task:
        agent, task = self._agents[message.recipient], message.as_task(self._tasks_of(message.recipient))
        self._add(agent, task)
        self._messages[message.id].is_sent = self._messages[message.id].is_read = True
        agent.status = "waiting"
        if self._requests[agent.request_id].status == "done":
            self._requests[agent.request_id].status = "working"
            self._finished.pop(agent.request_id, None)
        return task

    def _close_request(self, request_id: str) -> None:
        agents = [agent for agent in self._agents.values() if agent.request_id == request_id]
        is_done = any(a.manager_id is None and a.status == "done" for a in agents)
        if is_done and not any(self._has_open_task(a.id) for a in agents) and self._requests[request_id].status != "done":
            self._requests[request_id].status = "done"
            self._finished[request_id] = datetime.now(UTC)

    async def take(self, agent_id: str, machine: str) -> Lock | None:
        if agent_id not in self._agents or self._is_locked(agent_id):
            return None
        number = self._locks.get(agent_id, (0, 0.0))[0] + 1
        self._locks[agent_id] = (number, time.monotonic() + self.lock_seconds)
        self._agents[agent_id].machine = machine
        self._places.pop(agent_id, None)
        self._mark_crashed(agent_id)
        return Lock(agent_id, number)

    async def renew(self, lock: Lock) -> bool:
        try:
            self._check(lock)
        except LockLost:
            return False
        self._locks[lock.agent_id] = (lock.number, time.monotonic() + self.lock_seconds)
        return True

    async def release(self, lock: Lock) -> None:
        if self._locks.get(lock.agent_id, (0, 0.0))[0] == lock.number:
            self._locks[lock.agent_id] = (lock.number, 0.0)
            self._places.pop(lock.agent_id, None)
            self._mark_crashed(lock.agent_id)

    def _mark_crashed(self, agent_id: str) -> None:
        for run in self._runs.values():
            if run.agent_id == agent_id and run.result is None:
                run.result = "crashed"

    async def start(self, lock: Lock, agent: Agent, task: Task, limit: int | None = None) -> None:
        self._check(lock)
        if limit is not None:
            others = [m for m in await self.team(lock.agent_id) if m.is_open and m.agent.id != agent.id]
            if len(others) >= limit:
                raise TooManyOpen
        self._add(agent, task)

    async def mark_read(self, lock: Lock, message_ids: list[str]) -> None:
        self._check(lock)
        for message_id in message_ids:
            if message_id in self._messages:
                self._messages[message_id].is_read = True

    async def begin(self, lock: Lock, task_id: str) -> None:
        agent = self._check(lock)
        agent.status = self._tasks[task_id].status = "working"
        self._set_request(agent, "working")

    def _at_work(self) -> list[AtWork]:
        found = []
        for agent_id, place in self._places.items():
            if self._is_locked(agent_id):
                tasks = [task for task in self._tasks_of(agent_id) if task.status == "working" and not task.is_finished]
                files = [] if place == "turn" else [file for task in tasks for file in task.details.get("files") or []]
                found.append(AtWork(agent_id, place, files))
        return found

    async def start_task(self, lock: Lock, task_id: str, most: int) -> Task | None:
        agent, task = self._check(lock), self._tasks[task_id]
        first = next(each for each in self._tasks_of(agent.id) if not each.is_finished)
        if first is not task or not has_place_for_task(task, [other for other in self._at_work() if other.id != agent.id], most):
            return None
        self._places[agent.id] = "task"
        task.tries += 1
        await self.begin(lock, task_id)
        return deepcopy(task)

    async def take_place(self, lock: Lock, most: int) -> bool:
        agent = self._check(lock)
        has_place = has_place_for_turn([other for other in self._at_work() if other.id != agent.id], most)
        if has_place:
            self._places[agent.id] = "turn"
        return has_place

    async def set_place(self, lock: Lock, place: Place | None) -> None:
        self._check(lock)
        self._places.pop(lock.agent_id, None)
        if place:
            self._places[lock.agent_id] = place

    async def files_in_use(self) -> dict[str, list[str]]:
        return {other.id: other.files for other in self._at_work() if other.files}

    async def note(self, lock: Lock, task_id: str, details: dict[str, Any]) -> None:
        self._check(lock)
        self._tasks[task_id].details |= deepcopy(details)

    async def pause(self, lock: Lock, resets_at: float | None, shortest: float, longest: float, tell: Message) -> Message | None:
        self._check(lock)
        now = time.time()
        is_new, reset_at = which_limit(now, self._limit, resets_at)
        paused_until = now + min(max(reset_at - now, shortest), longest)
        self._limit = paused_until, reset_at if is_new or not self._limit else self._limit[1]
        for task in self._tasks_of(lock.agent_id):
            if not task.is_finished:
                task.tries = min(task.tries, 1)
        return self._deliver(tell) if is_new else None

    async def pause_ends_in(self) -> float | None:
        return self._limit and self._limit[0] - time.time()

    async def report(
        self,
        lock: Lock,
        task_id: str,
        status: str,
        result: str,
        *,
        finished: bool,
        agent_status: Status,
        details: dict[str, Any] | None = None,
        following: tuple[Agent, Task] | None = None,
        read: str | None = None,
        tell: Sequence[Message] = (),
    ) -> list[Task | Message]:
        agent, task = self._check(lock), self._tasks[task_id]
        task.status, task.result, task.is_finished = status, result, finished
        task.details = {key: value for key, value in task.details.items() if key != "failure"} | (details or {})
        agent.status = agent_status
        self._set_request(agent, agent_status)
        if following:
            self._add(*following)
        if read:
            await self.mark_read(lock, [read])
        to_send = [self._deliver(message) for message in tell]
        if finished and agent_status != "working":  # a manager is still working until close()
            if next_task := self._task_from_mail(agent.id):
                to_send.append(next_task)
            self._close_request(agent.request_id)
        return to_send

    async def close(self, lock: Lock) -> Task | None:
        agent = self._check(lock)
        agent.status = "done"
        self._set_request(agent, "done")
        next_task = self._task_from_mail(agent.id)
        self._close_request(agent.request_id)
        return next_task

    async def set_failed_starts(self, lock: Lock, count: int) -> None:
        self._check(lock).failed_starts = count

    async def save_pull(self, pull: Pull, lock: Lock) -> None:
        self._check(lock)
        known = self._pulls.get(pull.url, pull)
        self._pulls[pull.url] = replace(pull, told=list(known.told), failed_rounds=known.failed_rounds)

    async def pulls(self, request_id: str) -> list[Pull]:
        return [deepcopy(pull) for pull in self._pulls.values() if self._agents[pull.agent_id].request_id == request_id]

    async def due_pulls(self, every: float) -> list[Pull]:
        now = time.monotonic()
        due = [pull for pull in self._pulls.values() if pull.status == "open" and now - self._looked.get(pull.url, -every) >= every]
        self._looked |= {pull.url: now for pull in due}
        return deepcopy(due)

    async def update_pull(self, pull: Pull, told_before: list[str], tell: Sequence[Message] = ()) -> list[Task | Message]:
        known = self._pulls[pull.url]
        if known.told != told_before or known.status != "open":
            return []
        self._pulls[pull.url] = replace(known, status=pull.status, told=list(pull.told), failed_rounds=pull.failed_rounds)
        return [self._deliver(message) for message in tell]

    async def start_run(self, run: Run, lock: Lock) -> None:
        self._check(lock)
        self._runs[run.id] = replace(run, started_at=datetime.now(UTC))

    async def end_run(self, run_id: str, result: RunResult, cost_usd: float | None, error: str = "", *, lock: Lock) -> None:
        self._check(lock)
        run = self._runs[run_id]
        run.seconds = (datetime.now(UTC) - run.started_at).total_seconds()
        run.result, run.cost_usd, run.error = result, cost_usd, error

    async def save_session(self, lock: Lock, part: str, entries: list[dict[str, Any]]) -> None:
        self._check(lock)
        if not entries:
            return
        saved = self._sessions.setdefault((lock.agent_id, part), [])
        seen = {entry["uuid"] for entry in saved if entry.get("uuid") is not None}
        for entry in entries:
            if entry.get("uuid") is None or entry["uuid"] not in seen:
                saved.append(deepcopy(entry))
                seen.add(entry.get("uuid"))

    async def load_session(self, agent_id: str, part: str) -> list[dict[str, Any]] | None:
        return deepcopy(self._sessions.get((agent_id, part)))

    async def session_parts(self, agent_id: str) -> list[str]:
        return sorted(part for owner, part in self._sessions if owner == agent_id)

    async def messages(self, request_ids: list[str]) -> list[Message]:
        return [replace(message) for message in self._messages.values() if message.request_id in request_ids]

    async def last_entries(self, agent_ids: list[str], count: int) -> dict[str, list[dict[str, Any]]]:
        return {i: deepcopy(self._sessions[i, MAIN][-count:]) for i in agent_ids if (i, MAIN) in self._sessions}

    async def aclose(self) -> None:
        return None
