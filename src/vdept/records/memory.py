"""The records in memory, for tests. It behaves like the Postgres version, and the same tests check both."""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from .base import (
    LOCK_SECONDS,
    PERSON,
    RECENT_DAYS,
    RESEND_AFTER_SECONDS,
    Agent,
    Lock,
    LockLost,
    Member,
    Message,
    NobodyReads,
    Overview,
    Request,
    Run,
    RunResult,
    Status,
    Task,
    TooManyOpen,
)


class MemoryRecords:
    def __init__(self, lock_seconds: float = LOCK_SECONDS):
        self.lock_seconds = lock_seconds
        self._requests: dict[str, Request] = {}
        self._finished: dict[str, datetime] = {}  # request id to time
        self._conversations: dict[str, str] = {}  # conversation to its newest request id
        self._runs: dict[str, Run] = {}
        self._messages: dict[str, Message] = {}
        self._agents: dict[str, Agent] = {}
        self._tasks: dict[str, Task] = {}
        self._created: dict[str, float] = {}  # task or message id to time
        self._locks: dict[str, tuple[int, float]] = {}  # agent id to lock number and when it runs out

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
        self._add(manager, task)

    async def latest_request(self, conversation: str) -> str | None:
        return self._conversations.get(conversation)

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
            reviews = [self._seen_now(run) for run in self._runs.values() if run.agent_id is None and run.started_at > since]
        else:
            requests, reviews = [r for r in self._requests.values() if r.id == request_id], []
        ids = {r.id for r in requests}
        members = [await self._member(agent) for agent in self._agents.values() if agent.request_id in ids]
        return Overview([replace(r) for r in reversed(requests)], members, reviews)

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

    def _save_message(self, message: Message) -> None:
        self._messages[message.id] = replace(message)
        self._created[message.id] = time.monotonic()

    def _reopen(self, agent_id: str) -> None:
        self._agents[agent_id].status = "waiting"
        task = self._tasks_of(agent_id)[-1]
        task.status, task.is_finished = "working", False

    async def follow_up(self, message: Message) -> bool:
        agent = self._agents[message.recipient]
        is_first = agent.manager_id is None
        if not is_first and all(task.is_finished for task in self._tasks_of(agent.id)):
            raise NobodyReads(agent.id)
        self._save_message(message)
        if not is_first or agent.status != "done":
            return False
        self._reopen(agent.id)
        self._set_request(agent, "working")
        return True

    async def take(self, agent_id: str, machine: str) -> Lock | None:
        if agent_id not in self._agents or self._is_locked(agent_id):
            return None
        number = self._locks.get(agent_id, (0, 0.0))[0] + 1
        self._locks[agent_id] = (number, time.monotonic() + self.lock_seconds)
        self._agents[agent_id].machine = machine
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

    async def add_message(self, lock: Lock, message: Message) -> None:
        self._check(lock)
        self._save_message(message)

    async def mark_read(self, lock: Lock, message_ids: list[str]) -> None:
        self._check(lock)
        for message_id in message_ids:
            if message_id in self._messages:
                self._messages[message_id].is_read = True

    async def begin(self, lock: Lock, task_id: str) -> None:
        agent = self._check(lock)
        agent.status = self._tasks[task_id].status = "working"
        self._set_request(agent, "working")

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
    ) -> None:
        agent, task = self._check(lock), self._tasks[task_id]
        task.status, task.result, task.is_finished = status, result, finished
        task.details = {key: value for key, value in task.details.items() if key != "failure"} | (details or {})
        agent.status = agent_status
        self._set_request(agent, agent_status)
        if following:
            self._add(*following)
        if read:
            await self.mark_read(lock, [read])

    async def close(self, lock: Lock) -> bool:
        agent = self._check(lock)
        if any(m.recipient == agent.id and m.sender == PERSON and not m.is_read for m in self._messages.values()):
            self._reopen(agent.id)
            return False
        agent.status = "done"
        self._set_request(agent, "done")
        return True

    async def set_failed_starts(self, lock: Lock, count: int) -> None:
        self._check(lock).failed_starts = count

    async def start_run(self, run: Run, lock: Lock | None = None) -> None:
        if lock:
            self._check(lock)
        else:
            for earlier in self._runs.values():
                if (earlier.agent_id, earlier.role, earlier.about, earlier.result) == (None, run.role, run.about, None):
                    earlier.result = "crashed"
        self._runs[run.id] = replace(run, started_at=datetime.now(UTC))

    async def end_run(self, run_id: str, result: RunResult, cost_usd: float | None, error: str = "", lock: Lock | None = None) -> None:
        if lock:
            self._check(lock)
        run = self._runs[run_id]
        run.seconds = (datetime.now(UTC) - run.started_at).total_seconds()
        run.result, run.cost_usd, run.error = result, cost_usd, error

    async def aclose(self) -> None:
        return None
