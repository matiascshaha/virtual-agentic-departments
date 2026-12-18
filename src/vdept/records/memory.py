"""The records in memory, for tests. It behaves like the Postgres version, and the same tests check both."""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import replace
from typing import Any

from .base import LOCK_SECONDS, RESEND_AFTER_SECONDS, Agent, Lock, LockLost, Member, Status, Task, TooManyOpen


class MemoryRecords:
    def __init__(self, lock_seconds: float = LOCK_SECONDS):
        self.lock_seconds = lock_seconds
        self._requests: dict[str, str] = {}  # id to status
        self._agents: dict[str, Agent] = {}
        self._tasks: dict[str, Task] = {}
        self._created: dict[str, float] = {}  # task id to time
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
            self._requests[agent.request_id] = status

    def _add(self, agent: Agent, task: Task) -> None:
        self._agents.setdefault(agent.id, replace(agent, status="waiting", failed_starts=0, machine=None))
        self._tasks[task.id] = deepcopy(task)
        self._created[task.id] = time.monotonic()

    async def create_request(self, text: str, manager: Agent, task: Task) -> None:
        self._requests[manager.request_id] = "working"
        self._add(manager, task)

    async def get_agent(self, agent_id: str) -> Agent | None:
        agent = self._agents.get(agent_id)
        return agent and replace(agent, machine=agent.machine if self._is_locked(agent_id) else None)

    async def get_task(self, task_id: str) -> Task | None:
        return deepcopy(self._tasks.get(task_id))

    async def request_status(self, request_id: str) -> str | None:
        return self._requests.get(request_id)

    async def latest_task(self, agent_id: str) -> Task | None:
        tasks = self._tasks_of(agent_id)
        return deepcopy(tasks[-1]) if tasks else None

    async def team(self, manager_id: str) -> list[Member]:
        members = []
        for agent in self._agents.values():
            if agent.manager_id == manager_id:
                tasks = self._tasks_of(agent.id)
                is_open = any(not task.is_finished for task in tasks)
                members.append(Member(await self.get_agent(agent.id), deepcopy(tasks[-1]), is_open))
        return members

    async def unfinished(self, role: str) -> list[str]:
        return [a.id for a in self._agents.values() if a.role == role and a.status != "done" and not self._is_locked(a.id)]

    async def unsent(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Task]:
        before = time.monotonic() - older_than
        return [deepcopy(task) for task in self._tasks.values() if not task.is_sent and self._created[task.id] <= before]

    async def mark_sent(self, task_id: str) -> None:
        self._tasks[task_id].is_sent = True

    async def take(self, agent_id: str, machine: str) -> Lock | None:
        if agent_id not in self._agents or self._is_locked(agent_id):
            return None
        number = self._locks.get(agent_id, (0, 0.0))[0] + 1
        self._locks[agent_id] = (number, time.monotonic() + self.lock_seconds)
        self._agents[agent_id].machine = machine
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

    async def start(self, lock: Lock, agent: Agent, task: Task, limit: int | None = None) -> None:
        self._check(lock)
        if limit is not None:
            others = [m for m in await self.team(lock.agent_id) if m.is_open and m.agent.id != agent.id]
            if len(others) >= limit:
                raise TooManyOpen
        self._add(agent, task)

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
    ) -> None:
        agent, task = self._check(lock), self._tasks[task_id]
        task.status, task.result, task.is_finished = status, result, finished
        task.details = {key: value for key, value in task.details.items() if key != "failure"} | (details or {})
        agent.status = agent_status
        self._set_request(agent, agent_status)
        if following:
            self._add(*following)

    async def close(self, lock: Lock) -> None:
        agent = self._check(lock)
        agent.status = "done"
        self._set_request(agent, "done")

    async def set_failed_starts(self, lock: Lock, count: int) -> None:
        self._check(lock).failed_starts = count

    async def aclose(self) -> None:
        return None
