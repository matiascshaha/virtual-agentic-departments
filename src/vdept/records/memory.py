"""The records in memory, for tests. It behaves like the Postgres version, and the same tests check both."""

from __future__ import annotations

import re
import time
from collections.abc import Collection, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .base import (
    LOCK_SECONDS,
    MAIN,
    PERSON,
    RECENT_DAYS,
    RESEND_AFTER_SECONDS,
    STOPPED,
    Agent,
    AtWork,
    File,
    FollowedPull,
    Goal,
    Lock,
    LockLost,
    MainFailure,
    Member,
    Message,
    Overview,
    Place,
    Pull,
    Request,
    Run,
    RunResult,
    Status,
    Step,
    Stop,
    Task,
    TooManyOpen,
    has_place_for_task,
    has_place_for_turn,
    note_for_manager,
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
        self._main_failures: list[tuple[MainFailure, float]] = []  # with the time
        self._looked: dict[str, float] = {}  # a pull request's url to when it was last looked at
        self._agents: dict[str, Agent] = {}
        self._tasks: dict[str, Task] = {}
        self._created: dict[str, float] = {}  # task or message id to time
        self._locks: dict[str, tuple[int, float]] = {}  # agent id to lock number and when it runs out
        self._places: dict[str, Place] = {}  # agent id to its place
        self._limit: tuple[float, float] | None = None  # until when all agents pause, and the reset the person was told about
        self._goals: list[Goal] = []  # in their order
        self._last_goal = 0
        self._sources: dict[str, int] = {}  # the messages that added a goal or to one, and its number
        self._asked: dict[str, datetime] = {}  # request id to when the person last wrote to it
        self._started: dict[str, datetime] = {}  # request id to when it was made
        self._models: dict[str, str | None] = {}  # request id to the model that a person asked for
        self._resend: dict[str, datetime] = {}  # the tasks on hold, and when each is due
        self._unpushed: dict[str, dict[str, bytes]] = {}  # task id and repo to bundle
        self._stops: dict[str, Stop] = {}  # by request id
        self._threads: dict[str, dict[str, Any]] = {}  # by request id
        self._files: dict[str, dict[str, File]] = {}  # by conversation and file id
        self._followed: dict[tuple[str, str], tuple[FollowedPull, float]] = {}  # by conversation and url, with when GitHub was asked
        self._listening: dict[str, dict[str, Any]] = {}  # by conversation
        self._sent_files: dict[str, list[File]] = {}  # by message id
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

    async def create_request(
        self,
        text: str,
        manager: Agent,
        task: Task,
        conversation: str | None = None,
        by_itself: bool = False,
        model: str | None = None,
        instead_of: str | None = None,
    ) -> bool:
        if manager.request_id in self._requests:
            return False
        self._requests[manager.request_id] = Request(manager.request_id, text, "working", by_itself)
        self._started[manager.request_id] = datetime.now(UTC)
        self._models[manager.request_id] = model
        if conversation:
            await self.set_conversation(manager.request_id, conversation)
        if instead_of:
            for tracked in (*self._goals, *(failure for failure, _ in self._main_failures)):
                if tracked.request_id == instead_of:
                    tracked.request_id = manager.request_id
            self._requests[manager.request_id].by_itself = self._requests[instead_of].by_itself
            self._asked[manager.request_id] = datetime.now(UTC)
        self._add(manager, task)
        return True

    async def set_model(self, request_id: str, model: str | None) -> None:
        self._models[request_id] = model

    async def model(self, request_id: str) -> str | None:
        return self._models.get(request_id)

    async def latest_request(self, conversation: str) -> str | None:
        return self._conversations.get(conversation)

    async def conversation(self, request_id: str) -> str | None:
        return self._sent_from.get(request_id)

    async def set_conversation(self, request_id: str, conversation: str) -> None:
        self._conversations[conversation] = request_id
        self._sent_from[request_id] = conversation

    async def stop(self, request_id: str, managers: Collection[str], is_late: bool = False) -> bool:
        stop = self._stops.setdefault(request_id, Stop())
        is_new = not is_late and not stop.is_stopped and self._requests[request_id].status != "done"
        if is_new:
            stop.is_stopped, stop.count = True, stop.count + 1
        if stop.is_stopped:
            for task in self._tasks.values():
                agent = self._agents[task.agent_id]
                if agent.request_id != request_id or agent.manager_id is None or task.is_finished:
                    continue
                if agent.role in managers:
                    if task.status == "working":  # one that has not begun has its task still on its way
                        task.status, task.result, agent.status = "blocked", STOPPED, "blocked"
                else:
                    task.status, task.result, task.is_finished, task.is_sent = "blocked", STOPPED, True, True
                    task.details["stopped"], agent.status = True, "blocked"
                    self._resend.pop(task.id, None)
        return is_new

    async def stopped(self, request_id: str) -> Stop:
        return replace(self._stops.get(request_id, Stop()))

    async def save_thread(self, request_id: str, thread: dict[str, Any]) -> None:
        self._threads[request_id] = deepcopy(thread)

    async def thread(self, request_id: str) -> dict[str, Any] | None:
        return deepcopy(self._threads.get(request_id))

    def _in(self, prefix: str) -> list[str]:
        return [id_ for id_ in self._requests if self._sent_from.get(id_, "").startswith(prefix)]

    async def open_threads(self, prefix: str) -> list[str]:
        new = {id_ for id_, request in self._requests.items() if id_ not in self._threads and request.status != "done"}
        return [id_ for id_ in self._in(prefix) if id_ in new or self._threads.get(id_, {}).get("is_open")]

    async def recent_conversations(self, prefix: str, days: int, most: int) -> list[str]:
        since, last = datetime.now(UTC) - timedelta(days=days), {}
        for request_id, conversation in self._sent_from.items():
            times = [self._started.get(request_id), self._asked.get(request_id), self._finished.get(request_id)]
            at = max(time for time in times if time)
            if conversation.startswith(prefix) and at > since:
                last[conversation] = max(at, last.get(conversation, at))
        return sorted(last, key=last.get, reverse=True)[:most]

    async def listen(self, conversation: str, state: dict[str, Any]) -> None:
        self._listening[conversation] = deepcopy(state)

    async def listening(self, conversation: str) -> dict[str, Any] | None:
        return deepcopy(self._listening.get(conversation))

    async def update_listening(self, conversation: str, state: dict[str, Any]) -> bool:
        if conversation not in self._listening:
            return False
        self._listening[conversation] = deepcopy(state)
        return True

    async def stop_listening(self, conversation: str) -> None:
        self._listening.pop(conversation, None)

    async def all_listening(self, prefix: str) -> list[str]:
        return sorted(conversation for conversation in self._listening if conversation.startswith(prefix))

    async def last_writer(self, prefix: str) -> str | None:
        found = [id_ for id_ in self._in(prefix) if self._threads.get(id_, {}).get("person")]
        return self._threads[max(found, key=lambda id_: self._asked.get(id_, self._started[id_]))]["person"] if found else None

    async def save_files(self, conversation: str, files: Sequence[File]) -> None:
        for file in files:
            self._files.setdefault(conversation, {}).setdefault(file.id, replace(file))

    async def files(self, conversation: str) -> list[File]:
        return [File(file.id, file.name) for file in self._files.get(conversation, {}).values()]

    async def file_content(self, conversation: str, file_id: str) -> bytes:
        return self._files[conversation][file_id].content

    async def message_files(self, message_id: str) -> list[File]:
        return self._sent_files.get(message_id, [])

    async def latest_dated(self, prefix: str) -> str | None:
        return max((id_ for id_ in self._requests if re.fullmatch(rf"{prefix}-\d{{4}}-\d\d-\d\d", id_)), default=None)

    async def add_goal(self, text: str, conversation: str | None = None, source: str | None = None) -> Goal | None:
        if source in self._sources:
            return None
        self._last_goal += 1
        self._sources |= {source: self._last_goal} if source else {}
        self._goals.append(Goal(self._last_goal, text, conversation, source=source))
        return replace(self._goals[-1])

    async def goals(self) -> list[Goal]:
        at_work = [g for g in self._goals if g.request_id and self._requests[g.request_id].status != "done"]
        return [replace(g) for g in sorted(at_work, key=lambda g: g.number) + self._waiting_goals()]

    def _waiting_goals(self) -> list[Goal]:
        return [goal for goal in self._goals if goal.request_id is None]

    def _waiting_goal(self, number: int) -> Goal | None:
        return next((goal for goal in self._waiting_goals() if goal.number == number), None)

    async def change_goal(self, number: int, text: str) -> bool:
        if goal := self._waiting_goal(number):
            goal.text = text
        return goal is not None

    async def move_goal(self, number: int, place: int) -> bool:
        goal = self._waiting_goal(number)
        if goal is None:
            return False
        others = [other for other in self._waiting_goals() if other is not goal]
        others.insert(place - 1, goal)
        self._goals = [other for other in self._goals if other.request_id] + others
        return True

    async def add_to_goal(self, conversation: str, text: str, source: str) -> Goal | None:
        goal = next((goal for goal in self._waiting_goals() if goal.conversation == conversation), None)
        if goal and source not in self._sources:
            self._sources[source] = goal.number
            goal.text += f"\n\n{text}"
        return goal and replace(goal)

    async def goal_from(self, source: str) -> Goal | None:
        goal = next((goal for goal in self._goals if goal.number == self._sources.get(source)), None)
        return goal and replace(goal)

    async def remove_goal(self, number: int) -> Goal | None:
        goal = next((goal for goal in self._goals if goal.number == number), None)
        self._goals = [other for other in self._goals if other is not goal]
        return goal

    async def start_goal(self, number: int, manager: Agent, task: Task, seen: Collection[str]) -> Task | None:
        goal = self._waiting_goal(number)
        if goal is None or {g.request_id for g in await self.goals() if g.request_id} != set(seen):
            return None
        task = replace(task, instructions=goal.text)
        await self.create_request(goal.text, manager, task, goal.conversation, by_itself=True)
        goal.request_id = manager.request_id
        return task

    async def spent_today(self, time_zone: str) -> float:
        today = _start_of_day(time_zone)
        return sum((_cost(run) for run in self._runs.values() if run.result and run.started_at >= today), 0.0)

    async def started_by_itself(self, request_id: str) -> bool:
        return self._requests[request_id].by_itself

    async def may_wait(self, request_id: str, time_zone: str) -> bool:
        asked = self._asked.get(request_id)
        return self._requests[request_id].by_itself and (asked is None or asked < _start_of_day(time_zone))

    async def hold_task(self, task_id: str) -> None:
        if not self._tasks[task_id].is_finished:
            self._resend[task_id] = datetime.now(UTC)

    async def due_tasks(self, asked_today_in: str | None = None) -> list[tuple[Task, datetime]]:
        now, due = datetime.now(UTC), []
        for task_id in [task_id for task_id, at in self._resend.items() if at <= now]:
            request_id = self._agents[self._tasks[task_id].agent_id].request_id
            if asked_today_in is None or not await self.may_wait(request_id, asked_today_in):
                self._resend[task_id] = now + timedelta(minutes=1)
                due.append((deepcopy(self._tasks[task_id]), self._resend[task_id]))
        return due

    async def task_resent(self, task_id: str, claimed: datetime) -> None:
        if self._resend.get(task_id) == claimed:
            del self._resend[task_id]

    async def add_notice(self, message: Message) -> bool:
        if message.id in self._messages:
            return False
        self._deliver(message)
        return True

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
        reviews = [r for r in self._runs.values() if request_id is None and r.agent_id is None and r.started_at > since]
        paused_for = max(await self.pause_ends_in() or 0.0, 0.0)
        requests = [replace(r, status="stopped" if self._is_stopped(r.id) and r.status != "done" else r.status) for r in requests]
        return Overview(requests[::-1], members, open_pulls, reviews, paused_for)

    def _is_stopped(self, request_id: str) -> bool:
        return self._stops.get(request_id, Stop()).is_stopped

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
        elif message.sender == PERSON:
            self._asked[message.request_id] = datetime.now(UTC)
            if self._is_stopped(message.request_id):
                stop = self._stops[message.request_id]
                stop.is_stopped, stop.resumed_by = False, message.id
                boss = await self.first_manager(message.request_id)
                if message.recipient != boss.id:
                    self._save(note_for_manager(message, boss.id))
        return self._deliver(message)

    def _has_open_task(self, agent_id: str) -> bool:
        return any(not task.is_finished for task in self._tasks_of(agent_id))

    def _save(self, message: Message) -> None:
        self._sent_files[message.id] = [File(str(number), file.name, file.content) for number, file in enumerate(message.files)]
        named = [File(file.id, file.name) for file in self._sent_files[message.id]]
        self._messages[message.id] = replace(message, created_at=datetime.now(UTC), files=named)
        self._created[message.id] = time.monotonic()

    def _deliver(self, message: Message) -> Task | Message:
        self._save(message)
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
        number, until = self._locks.get(agent_id, (0, 0.0))
        number += 1
        self._locks[agent_id] = (number, time.monotonic() + self.lock_seconds)
        self._agents[agent_id].machine = machine
        self._places.pop(agent_id, None)
        self._mark_crashed(agent_id, time.monotonic() - until if until else 0.0)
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

    def _mark_crashed(self, agent_id: str, seconds_ago: float = 0.0) -> None:
        for run in self._runs.values():
            if run.agent_id == agent_id and run.result is None:
                run.seconds = max(0.0, (datetime.now(UTC) - run.started_at).total_seconds() - seconds_ago)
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

    async def save_steps(self, lock: Lock, steps: Sequence[Step]) -> None:
        self._check(lock).steps = [replace(step) for step in steps]

    async def begin(self, lock: Lock, task_id: str) -> None:
        agent = self._check(lock)
        agent.status = self._tasks[task_id].status = "working"
        self._resend.pop(task_id, None)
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
        first = next((each for each in self._tasks_of(agent.id) if not each.is_finished), None)  # none: stopped just now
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
        self._resend.pop(task_id, None)
        if finished:
            for other in self._tasks.values():
                if other.agent_id == lock.agent_id:
                    self._unpushed.pop(other.id, None)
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
        due = [pull for pull in due if not self._is_stopped(self._agents[pull.agent_id].request_id)]
        self._looked |= {pull.url: now for pull in due}
        return deepcopy(due)

    async def update_pull(self, pull: Pull, told_before: list[str], tell: Sequence[Message] = ()) -> list[Task | Message]:
        known = self._pulls[pull.url]
        if known.told != told_before or known.status != "open":
            return []
        self._pulls[pull.url] = replace(known, status=pull.status, told=list(pull.told), failed_rounds=pull.failed_rounds)
        return [self._deliver(message) for message in tell]

    async def follow_pull(self, followed: FollowedPull) -> bool:
        key = followed.conversation, followed.url
        is_new = key not in self._followed
        self._followed.setdefault(key, (deepcopy(followed), float("-inf")))
        return is_new

    async def followed_pulls(self, conversation: str) -> list[FollowedPull]:
        return deepcopy([followed for followed, _ in self._followed.values() if followed.conversation == conversation])

    async def due_followed(self, every: float) -> list[FollowedPull]:
        now = time.monotonic()
        due = [followed for followed, at in self._followed.values() if now - at >= every]
        self._followed |= {(followed.conversation, followed.url): (followed, now) for followed in due}
        return deepcopy(due)

    async def update_followed(self, followed: FollowedPull) -> None:
        key = followed.conversation, followed.url
        if key in self._followed:
            self._followed[key] = deepcopy(followed), self._followed[key][1]

    async def unfollow_pull(self, conversation: str, url: str) -> None:
        self._followed.pop((conversation, url), None)

    async def main_failures(self, repo: str) -> list[MainFailure]:
        now = time.monotonic()
        return [replace(failure, seconds_ago=now - at) for failure, at in reversed(self._main_failures) if failure.repo == repo]

    def _save_failure(self, failure: MainFailure) -> bool:
        if any((known.repo, known.number) == (failure.repo, failure.number) for known, _ in self._main_failures):
            return False
        self._main_failures.append((failure, time.monotonic()))
        return True

    async def start_for_failure(self, failure: MainFailure, manager: Agent, task: Task, conversation: str | None = None) -> bool:
        return self._save_failure(failure) and await self.create_request(task.instructions, manager, task, conversation, by_itself=True)

    async def tell_about_failure(self, failure: MainFailure, message: Message) -> Task | Message | None:
        return self._deliver(message) if self._save_failure(failure) else None

    async def start_run(self, run: Run, lock: Lock) -> None:
        self._check(lock)
        self._runs[run.id] = replace(run, started_at=datetime.now(UTC))

    async def end_run(self, run_id: str, result: RunResult, cost_usd: float | None, error: str = "", *, lock: Lock) -> None:
        self._check(lock)
        run = self._runs[run_id]
        run.seconds = (datetime.now(UTC) - run.started_at).total_seconds()
        run.result, run.cost_usd, run.error = result, cost_usd, error

    async def add_review(self, run: Run) -> None:
        self._runs[run.id] = replace(run, seconds=(datetime.now(UTC) - run.started_at).total_seconds())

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

    async def keep_unpushed(self, lock: Lock, task_id: str, repo: str, bundle: bytes) -> None:
        self._check(lock)
        self._unpushed.setdefault(task_id, {})[repo] = bundle

    async def unpushed(self, task_id: str) -> dict[str, bytes]:
        task, found = self._tasks.get(task_id), {}
        for other in self._tasks.values():  # oldest first
            if task and other.agent_id == task.agent_id and other.details.get("stopped"):
                found |= self._unpushed.get(other.id, {})
        return found | self._unpushed.get(task_id, {})

    async def session_parts(self, agent_id: str) -> list[str]:
        return sorted(part for owner, part in self._sessions if owner == agent_id)

    async def messages(self, request_ids: list[str]) -> list[Message]:
        return [replace(message) for message in self._messages.values() if message.request_id in request_ids]

    async def last_entries(self, agent_ids: list[str], count: int) -> dict[str, list[dict[str, Any]]]:
        return {i: deepcopy(self._sessions[i, MAIN][-count:]) for i in agent_ids if (i, MAIN) in self._sessions}

    async def aclose(self) -> None:
        return None


def _start_of_day(time_zone: str) -> datetime:
    return datetime.now(ZoneInfo(time_zone)).replace(hour=0, minute=0, second=0, microsecond=0)


def _cost(run: Run) -> float:
    if run.cost_usd is not None or not run.max_usd or not run.max_seconds:
        return run.cost_usd or 0.0
    return run.max_usd * min(1.0, run.seconds / run.max_seconds)
