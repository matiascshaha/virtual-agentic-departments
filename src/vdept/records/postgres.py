"""The records in Postgres. Each method is one short transaction, so no row stays locked while an agent works.

Only the database's clock counts: the clocks of the machines can differ.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import datetime
from importlib import resources
from typing import Any

import asyncpg

from .base import (
    LOCK_SECONDS,
    MAIN,
    NEW_HOURS,
    PERSON,
    RECENT_DAYS,
    RESEND_AFTER_SECONDS,
    STOPPED,
    Agent,
    AtWork,
    FailedJob,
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

MOST_CONNECTIONS = 4  # per process; they close again when idle
CONNECT_SECONDS = 5

AGENT = """id, request_id, role, branch, manager_id, name, status, failed_starts,
    case when locked_until > now() then machine end as machine, steps"""
PULL = "url, agent_id, repo, number, branch, commit, status, is_held, told, failed_rounds, has_passed"
TASK = "id, agent_id, instructions, details, status, result, sent_at is not null as is_sent, finished_at is not null as is_finished, tries"
MESSAGE = (
    "id, request_id, sender, recipient, text, expects_reply, sent_at is not null as is_sent, read_at is not null as is_read, created_at, "
    "options, model, (select coalesce(jsonb_agg(f.name order by f.position), '[]') from sent_files f where f.message_id = messages.id) as files"
)
RUN = """id, agent_id, task_id, role, version, about, machine, started_at, result, error, cost_usd::float8 as cost_usd,
    max_usd::float8 as max_usd, max_seconds::float8 as max_seconds,
    case when result is null or ended_at is not null then extract(epoch from coalesce(ended_at, now()) - started_at)::float8 end as seconds"""

GOAL = "number, text, conversation, request_id, source"
STOPS_AT_LIMIT = "(by_itself and (asked_at is null or asked_at < date_trunc('day', now() at time zone $1) at time zone $1))"


PAUSE_ENDS_IN = "select extract(epoch from paused_until - now())::float8 from plan_limit"


class RecordsUnavailable(Exception):
    """The database cannot be reached."""


def _agent(row: asyncpg.Record) -> Agent:
    return Agent(**{**dict(row), "steps": [Step(**step) for step in json.loads(row["steps"])]})


def _message(row: asyncpg.Record) -> Message:
    files = [File(str(number), name) for number, name in enumerate(json.loads(row["files"]))]
    return Message(**{**dict(row), "options": json.loads(row["options"]), "files": files})


def _task(row: Mapping[str, Any]) -> Task:
    return Task(**{**dict(row), "details": json.loads(row["details"])})


def _pull(row: asyncpg.Record) -> Pull:
    return Pull(**{**dict(row), "told": json.loads(row["told"])})


class PostgresRecords:
    def __init__(self, pool: asyncpg.Pool, lock_seconds: float = LOCK_SECONDS):
        self.pool, self.lock_seconds = pool, lock_seconds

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
        async with self._changing() as db:
            is_new = await _create_request(db, text, manager, task, conversation, by_itself, model)
            if is_new and instead_of:
                await db.execute("update goals set request_id = $1 where request_id = $2", manager.request_id, instead_of)
                await db.execute("update main_failures set request_id = $1 where request_id = $2", manager.request_id, instead_of)
                await db.execute(
                    "update requests set by_itself = (select by_itself from requests where id = $2), asked_at = now() where id = $1",
                    manager.request_id,
                    instead_of,
                )
            return is_new

    async def set_model(self, request_id: str, model: str | None) -> None:
        await self.pool.execute("update requests set model = $2 where id = $1", request_id, model)

    async def model(self, request_id: str) -> str | None:
        return await self.pool.fetchval("select model from requests where id = $1", request_id)

    async def latest_request(self, conversation: str) -> str | None:
        return await self.pool.fetchval("select id from requests where conversation = $1 order by created_at desc limit 1", conversation)

    async def conversation(self, request_id: str) -> str | None:
        return await self.pool.fetchval("select conversation from requests where id = $1", request_id)

    async def set_conversation(self, request_id: str, conversation: str) -> None:
        await self.pool.execute("update requests set conversation = $2 where id = $1", request_id, conversation)

    async def stop(self, request_id: str, managers: Collection[str], is_late: bool = False) -> bool:
        async with self._changing() as db:
            team = await db.fetch(
                "select id, role = any($2::text[]) as is_manager from agents where request_id = $1 and manager_id is not null",
                *(request_id, list(managers)),
            )
            await _keep(db, *(row["id"] for row in team))
            is_new = not is_late and await db.fetchval(
                """update requests set is_stopped = true, stops = stops + 1 where id = $1 and status <> 'done' and not is_stopped
                   returning true""",
                request_id,
            )
            if not await db.fetchval("select is_stopped from requests where id = $1 for no key update", request_id):
                return False
            ended = await db.fetch(
                """update tasks set status = 'blocked', result = $2, details = details || '{"stopped": true}', finished_at = now(),
                          sent_at = coalesce(sent_at, now()), resend_at = null
                   where agent_id = any($1::text[]) and finished_at is null returning agent_id""",
                [row["id"] for row in team if not row["is_manager"]],
                STOPPED,
            )
            waiting = await db.fetch(  # not one that has not begun: its task is still on its way
                """update tasks set status = 'blocked', result = $2
                   where agent_id = any($1::text[]) and finished_at is null and status = 'working' returning agent_id""",
                [row["id"] for row in team if row["is_manager"]],
                STOPPED,
            )
            await db.execute(
                "update agents set status = 'blocked' where id = any($1::text[])", [row["agent_id"] for row in ended + waiting]
            )
            return bool(is_new)

    async def stopped(self, request_id: str) -> Stop:
        row = await self.pool.fetchrow("select is_stopped, stops as count, resumed_by from requests where id = $1", request_id)
        return Stop(**dict(row)) if row else Stop()

    async def save_thread(self, request_id: str, thread: dict[str, Any]) -> None:
        await self.pool.execute("update requests set thread = $2::jsonb where id = $1", request_id, json.dumps(thread))

    async def thread(self, request_id: str) -> dict[str, Any] | None:
        return json.loads(await self.pool.fetchval("select thread from requests where id = $1", request_id) or "null")

    async def open_threads(self, prefix: str) -> list[str]:
        rows = await self.pool.fetch(
            """select id from requests where starts_with(conversation, $1) and (thread @> '{"is_open": true}'
                   or (thread is null and status <> 'done' and created_at > now() - make_interval(hours => $2)))
               order by created_at, id""",
            prefix,
            NEW_HOURS,
        )
        return [row["id"] for row in rows]

    async def recent_conversations(self, prefix: str, days: int, most: int) -> list[str]:
        rows = await self.pool.fetch(
            """select conversation from requests where starts_with(conversation, $1)
               group by conversation having max(greatest(created_at, asked_at, finished_at)) > now() - make_interval(days => $2)
               order by max(greatest(created_at, asked_at, finished_at)) desc limit $3""",
            prefix,
            days,
            most,
        )
        return [row["conversation"] for row in rows]

    async def listen(self, conversation: str, state: dict[str, Any]) -> None:
        await self.pool.execute(
            "insert into listening (conversation, state) values ($1, $2::jsonb) on conflict (conversation) do update set state = $2::jsonb",
            conversation,
            json.dumps(state),
        )

    async def listening(self, conversation: str) -> dict[str, Any] | None:
        return json.loads(await self.pool.fetchval("select state from listening where conversation = $1", conversation) or "null")

    async def update_listening(self, conversation: str, state: dict[str, Any]) -> bool:
        return bool(
            await self.pool.fetchval(
                "update listening set state = $2::jsonb where conversation = $1 returning true", conversation, json.dumps(state)
            )
        )

    async def stop_listening(self, conversation: str) -> None:
        await self.pool.execute("delete from listening where conversation = $1", conversation)

    async def all_listening(self, prefix: str) -> list[str]:
        rows = await self.pool.fetch("select conversation from listening where starts_with(conversation, $1) order by 1", prefix)
        return [row["conversation"] for row in rows]

    async def last_writer(self, prefix: str) -> str | None:
        return await self.pool.fetchval(
            """select thread ->> 'person' from requests where starts_with(conversation, $1) and thread ->> 'person' is not null
               order by coalesce(asked_at, created_at) desc limit 1""",
            prefix,
        )

    async def save_files(self, conversation: str, files: Sequence[File]) -> None:
        async with self._changing() as db:
            for file in files:
                await db.execute(
                    """insert into files (conversation, id, name, content, created_at) values ($1, $2, $3, $4, clock_timestamp())
                       on conflict do nothing""",
                    conversation,
                    file.id,
                    file.name,
                    file.content,
                )

    async def files(self, conversation: str) -> list[File]:
        rows = await self.pool.fetch("select id, name from files where conversation = $1 order by created_at, id", conversation)
        return [File(row["id"], row["name"]) for row in rows]

    async def file_content(self, conversation: str, file_id: str) -> bytes:
        return await self.pool.fetchval("select content from files where conversation = $1 and id = $2", conversation, file_id)

    async def message_files(self, message_id: str) -> list[File]:
        rows = await self.pool.fetch("select position, name, content from sent_files where message_id = $1 order by position", message_id)
        return [File(str(row["position"]), row["name"], row["content"]) for row in rows]

    async def latest_dated(self, prefix: str) -> str | None:
        return await self.pool.fetchval("select id from requests where id like $1 order by id desc limit 1", f"{prefix}-____-__-__")

    async def add_goal(self, text: str, conversation: str | None = None, source: str | None = None) -> Goal | None:
        async with self._changing_goals() as db:
            row = await db.fetchrow(
                f"""insert into goals (text, conversation, source, position)
                    values ($1, $2, $3, (select coalesce(max(position), 0) + 1 from goals))
                    on conflict (source) do nothing returning {GOAL}""",
                text,
                conversation,
                source,
            )
        return row and Goal(**dict(row))

    async def goals(self) -> list[Goal]:
        rows = await self.pool.fetch(
            f"""select {GOAL} from goals
                where request_id is null or exists (select from requests where id = request_id and status <> 'done')
                order by request_id is null, case when request_id is null then position end, number"""
        )
        return [Goal(**dict(row)) for row in rows]

    async def change_goal(self, number: int, text: str) -> bool:
        return bool(
            await self.pool.fetchval("update goals set text = $2 where number = $1 and request_id is null returning true", number, text)
        )

    async def move_goal(self, number: int, place: int) -> bool:
        async with self._changing_goals() as db:
            order = [row["number"] for row in await db.fetch("select number from goals where request_id is null order by position, number")]
            if number not in order:
                return False
            order.remove(number)
            order.insert(place - 1, number)
            await db.execute(
                "update goals set position = place from unnest($1::integer[]) with ordinality as t(moved, place) where number = moved",
                order,
            )
            return True

    async def add_to_goal(self, conversation: str, text: str, source: str) -> Goal | None:
        row = await self.pool.fetchrow(
            f"""update goals set replies = array_append(array_remove(replies, $3), $3),
                    text = case when $3 = any(replies) then text else text || E'\\n\\n' || $2 end
                where conversation = $1 and request_id is null returning {GOAL}""",
            conversation,
            text,
            source,
        )
        return row and Goal(**dict(row))

    async def goal_from(self, source: str) -> Goal | None:
        row = await self.pool.fetchrow(f"select {GOAL} from goals where source = $1 or $1 = any(replies)", source)
        return row and Goal(**dict(row))

    async def remove_goal(self, number: int) -> Goal | None:
        row = await self.pool.fetchrow(f"delete from goals where number = $1 returning {GOAL}", number)
        return row and Goal(**dict(row))

    async def start_goal(self, number: int, manager: Agent, task: Task, seen: Collection[str]) -> Task | None:
        async with self._changing_goals() as db:
            at_work = await db.fetch("select request_id from goals join requests on requests.id = request_id where status <> 'done'")
            goal = await db.fetchrow(f"select {GOAL} from goals where number = $1 and request_id is null", number)
            if goal is None or {row["request_id"] for row in at_work} != set(seen):
                return None
            task = replace(task, instructions=goal["text"])
            await _create_request(db, goal["text"], manager, task, goal["conversation"], by_itself=True)
            await db.execute("update goals set request_id = $2 where number = $1", number, manager.request_id)
            return task

    @contextlib.asynccontextmanager
    async def _changing_goals(self) -> AsyncIterator[asyncpg.Connection]:
        """One at a time, because the order and who is next depend on all of them."""
        async with self._changing() as db:
            await db.execute("lock table goals in exclusive mode")
            yield db

    async def spent_today(self, time_zone: str) -> float:
        return await self.pool.fetchval(
            """select coalesce(sum(coalesce(
                       cost_usd, max_usd * least(1, extract(epoch from ended_at - started_at) / nullif(max_seconds, 0)))), 0)::float8
               from runs where ended_at is not null and started_at >= date_trunc('day', now() at time zone $1) at time zone $1""",
            time_zone,
        )

    async def started_by_itself(self, request_id: str) -> bool:
        return bool(await self.pool.fetchval("select by_itself from requests where id = $1", request_id))

    async def may_wait(self, request_id: str, time_zone: str) -> bool:
        return bool(await self.pool.fetchval(f"select {STOPS_AT_LIMIT} from requests where id = $2", time_zone, request_id))

    async def hold_task(self, task_id: str) -> None:
        await self.pool.execute("update tasks set resend_at = now() where id = $1 and finished_at is null", task_id)

    async def due_tasks(self, asked_today_in: str | None = None) -> list[tuple[Task, datetime]]:
        rows = await self.pool.fetch(
            f"""update tasks set resend_at = now() + interval '1 minute' where id in (
                    select tasks.id from tasks join agents on agents.id = agent_id join requests on requests.id = request_id
                    where resend_at <= now() and tasks.finished_at is null and ($1::text is null or not {STOPS_AT_LIMIT})
                    for update of tasks skip locked)
                returning {TASK}, resend_at""",
            asked_today_in,
        )
        return [(_task({key: value for key, value in row.items() if key != "resend_at"}), row["resend_at"]) for row in rows]

    async def task_resent(self, task_id: str, claimed: datetime) -> None:
        await self.pool.execute("update tasks set resend_at = null where id = $1 and resend_at = $2", task_id, claimed)

    async def add_notice(self, message: Message) -> bool:
        try:
            async with self._changing() as db:
                await _add_message(db, message)
        except asyncpg.UniqueViolationError:
            return False
        return True

    async def first_manager(self, request_id: str) -> Agent | None:
        row = await self.pool.fetchrow(f"select {AGENT} from agents where request_id = $1 and manager_id is null", request_id)
        return row and _agent(row)

    async def get_agent(self, agent_id: str) -> Agent | None:
        row = await self.pool.fetchrow(f"select {AGENT} from agents where id = $1", agent_id)
        return row and _agent(row)

    async def get_task(self, task_id: str) -> Task | None:
        row = await self.pool.fetchrow(f"select {TASK} from tasks where id = $1", task_id)
        return row and _task(row)

    async def request_status(self, request_id: str) -> str | None:
        return await self.pool.fetchval("select status from requests where id = $1", request_id)

    async def latest_task(self, agent_id: str) -> Task | None:
        row = await self.pool.fetchrow(f"select {TASK} from tasks where agent_id = $1 order by created_at desc limit 1", agent_id)
        return row and _task(row)

    async def team(self, manager_id: str) -> list[Member]:
        async with self._reading() as db:
            return await _members(db, "manager_id = $1", manager_id)

    async def overview(self, request_id: str | None = None) -> Overview:
        async with self._reading() as db:
            requests = await db.fetch(
                """select id, text, case when is_stopped and status <> 'done' then 'stopped' else status end as status, by_itself from requests
                   where case when $1::text is null then finished_at is null or finished_at > now() - make_interval(days => $2)
                         else id = $1 end
                   order by created_at desc, id""",
                request_id,
                RECENT_DAYS,
            )
            members = await _members(db, "request_id = any($1::text[])", [row["id"] for row in requests])
            pulls = await db.fetch(
                f"""select {PULL} from pull_requests where status = 'open'
                    and agent_id in (select id from agents where request_id = any($1::text[])) order by created_at, url""",
                [row["id"] for row in requests],
            )
            reviews = await db.fetch(
                f"""select {RUN} from runs where agent_id is null and $1::text is null and started_at > now() - make_interval(days => $2)
                    order by started_at, id""",
                request_id,
                RECENT_DAYS,
            )
            paused_for = await db.fetchval(PAUSE_ENDS_IN)
        return Overview(
            [Request(**dict(row)) for row in requests],
            members,
            [_pull(row) for row in pulls],
            [Run(**dict(row)) for row in reviews],
            max(paused_for or 0.0, 0.0),
        )

    @contextlib.asynccontextmanager
    async def _reading(self) -> AsyncIterator[asyncpg.Connection]:
        """Several reads that all see the same moment."""
        async with self.pool.acquire() as db, db.transaction(isolation="repeatable_read", readonly=True):
            yield db

    async def unfinished(self, role: str) -> list[str]:
        rows = await self.pool.fetch(
            "select id from agents where role = $1 and status <> 'done' and (locked_until is null or locked_until <= now())", role
        )
        return [row["id"] for row in rows]

    async def unsent(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Task]:
        rows = await self.pool.fetch(
            f"select {TASK} from tasks where sent_at is null and created_at <= now() - make_interval(secs => $1) order by created_at",
            older_than,
        )
        return [_task(row) for row in rows]

    async def mark_sent(self, task_id: str) -> None:
        await self.pool.execute("update tasks set sent_at = now() where id = $1", task_id)

    async def unsent_messages(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Message]:
        rows = await self.pool.fetch(
            f"select {MESSAGE} from messages where sent_at is null and created_at <= now() - make_interval(secs => $1) order by created_at",
            older_than,
        )
        return [_message(row) for row in rows]

    async def mark_message_sent(self, message_id: str) -> None:
        await self.pool.execute("update messages set sent_at = now() where id = $1", message_id)

    async def get_message(self, message_id: str) -> Message | None:
        row = await self.pool.fetchrow(f"select {MESSAGE} from messages where id = $1", message_id)
        return row and _message(row)

    async def add_message(self, message: Message, lock: Lock | None = None) -> Task | Message:
        async with self._holding(lock, message.recipient) if lock else self._changing() as db:
            if not lock and message.sender == PERSON:
                boss = await db.fetchval("select id from agents where request_id = $1 and manager_id is null", message.request_id)
                await _keep(db, message.recipient, boss)
                was_stopped = await db.fetchval("select is_stopped from requests where id = $1 for no key update", message.request_id)
                await db.execute(
                    """update requests set asked_at = now(), is_stopped = false,
                              resumed_by = case when is_stopped then $2 else resumed_by end where id = $1""",
                    message.request_id,
                    message.id,
                )
                if was_stopped and message.recipient != boss:
                    await _add_message(db, note_for_manager(message, boss))
            elif not lock:
                await _keep(db, message.recipient)
            return await _deliver(db, message)

    async def take(self, agent_id: str, machine: str) -> Lock | None:
        async with self.pool.acquire() as db, db.transaction():
            held_until = await db.fetchval("select locked_until from agents where id = $1 for no key update", agent_id)
            number = await db.fetchval(
                """update agents
                   set machine = $2, locked_until = now() + make_interval(secs => $3), lock_number = lock_number + 1, place = null
                   where id = $1 and (locked_until is null or locked_until <= now())
                   returning lock_number""",
                agent_id,
                machine,
                self.lock_seconds,
            )
            if number is None:
                return None
            await _mark_crashed(db, agent_id, held_until)
        return Lock(agent_id, number)

    async def renew(self, lock: Lock) -> bool:
        """A lock that ran out but that nobody took is still ours."""
        renewed = await self.pool.fetchval(
            """update agents set locked_until = now() + make_interval(secs => $3)
               where id = $1 and lock_number = $2 and locked_until is not null returning true""",
            lock.agent_id,
            lock.number,
            self.lock_seconds,
        )
        return bool(renewed)

    async def release(self, lock: Lock) -> None:
        with contextlib.suppress(LockLost):
            async with self._holding(lock) as db:
                await _mark_crashed(db, lock.agent_id)
                await db.execute("update agents set locked_until = null, place = null where id = $1", lock.agent_id)

    @contextlib.asynccontextmanager
    async def _holding(self, lock: Lock, *others: str) -> AsyncIterator[asyncpg.Connection]:
        """A transaction in which the lock cannot change hands, and the agents to write to cannot start or finish anything."""
        async with self._changing() as db:
            await _keep(db, lock.agent_id, *others)
            held = await db.fetchval(
                "select true from agents where id = $1 and lock_number = $2 and locked_until is not null", lock.agent_id, lock.number
            )
            if not held:
                raise LockLost(lock)
            yield db

    async def start(self, lock: Lock, agent: Agent, task: Task, limit: int | None = None) -> None:
        async with self._holding(lock) as db:
            if limit is not None:
                others = await db.fetchval(
                    """select count(distinct tasks.agent_id) from tasks join agents on agents.id = tasks.agent_id
                       where agents.manager_id = $1 and tasks.agent_id <> $2 and tasks.finished_at is null""",
                    lock.agent_id,
                    agent.id,
                )
                if others >= limit:
                    raise TooManyOpen
            await _add(db, agent, task)

    async def mark_read(self, lock: Lock, message_ids: list[str]) -> None:
        async with self._holding(lock) as db:
            await _mark_read(db, message_ids)

    async def save_steps(self, lock: Lock, steps: Sequence[Step]) -> None:
        async with self._holding(lock) as db:
            await db.execute(
                "update agents set steps = $2::jsonb where id = $1", lock.agent_id, json.dumps([asdict(step) for step in steps])
            )

    async def begin(self, lock: Lock, task_id: str) -> None:
        async with self._holding(lock) as db:
            await db.execute("update tasks set status = 'working', resend_at = null where id = $1", task_id)
            await _set_status(db, lock, "working")

    async def start_task(self, lock: Lock, task_id: str, most: int) -> Task | None:
        async with self._giving_places(lock) as (db, others):
            task = _task(await db.fetchrow(f"select {TASK} from tasks where id = $1", task_id))
            has_earlier = await db.fetchval(
                """select exists (select from tasks where agent_id = $1 and finished_at is null
                   and created_at < (select created_at from tasks where id = $2))""",
                lock.agent_id,
                task_id,
            )
            if task.is_finished or has_earlier or not has_place_for_task(task, others, most):  # finished: stopped just now
                return None
            await _set_place(db, lock, "task")
            await _set_status(db, lock, "working")
            return _task(
                await db.fetchrow(
                    f"update tasks set status = 'working', tries = tries + 1, resend_at = null where id = $1 returning {TASK}", task_id
                )
            )

    async def take_place(self, lock: Lock, most: int) -> bool:
        async with self._giving_places(lock) as (db, others):
            has_place = has_place_for_turn(others, most)
            if has_place:
                await _set_place(db, lock, "turn")
            return has_place

    @contextlib.asynccontextmanager
    async def _giving_places(self, lock: Lock) -> AsyncIterator[tuple[asyncpg.Connection, list[AtWork]]]:
        """One machine at a time, so that two of them cannot give away the same last place."""
        async with self._holding(lock) as db:
            await db.execute("select pg_advisory_xact_lock(hashtext('vd places of ' || current_schema()))")
            yield db, [other for other in await _at_work(db) if other.id != lock.agent_id]

    async def set_place(self, lock: Lock, place: Place | None) -> None:
        async with self._holding(lock) as db:
            await _set_place(db, lock, place)

    async def files_in_use(self) -> dict[str, list[str]]:
        async with self.pool.acquire() as db:
            return {other.id: other.files for other in await _at_work(db) if other.files}

    async def note(self, lock: Lock, task_id: str, details: dict[str, Any]) -> None:
        async with self._holding(lock) as db:
            await db.execute("update tasks set details = details || $2::jsonb where id = $1", task_id, json.dumps(details))

    async def pause(self, lock: Lock, resets_at: float | None, shortest: float, longest: float, tell: Message) -> Message | None:
        async with self._holding(lock) as db:
            await db.execute("lock table plan_limit in share row exclusive mode")  # agents reach the limit together
            row = await db.fetchrow(
                """select extract(epoch from now())::float8 as now, extract(epoch from paused_until)::float8 as paused_until,
                          extract(epoch from told_reset_at)::float8 as told from (select 1) as one left join plan_limit on true"""
            )
            before = None if row["told"] is None else (row["paused_until"], row["told"])
            is_new, reset_at = which_limit(row["now"], before, resets_at)
            await db.execute(
                """insert into plan_limit (paused_until, told_reset_at)
                   values (now() + make_interval(secs => $1), to_timestamp($2)) on conflict (is_only) do update
                   set paused_until = excluded.paused_until,
                       told_reset_at = case when $3 then excluded.told_reset_at else plan_limit.told_reset_at end""",
                min(max(reset_at - row["now"], shortest), longest),
                reset_at,
                is_new,
            )
            await db.execute("update tasks set tries = least(tries, 1) where agent_id = $1 and finished_at is null", lock.agent_id)
            return await _deliver(db, tell) if is_new else None

    async def pause_ends_in(self) -> float | None:
        return await self.pool.fetchval(PAUSE_ENDS_IN)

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
        async with self._holding(lock, *(message.recipient for message in tell)) as db:
            await db.execute(
                """update tasks set status = $2, result = $3, details = (details - 'failure') || $4::jsonb,
                   finished_at = case when $5 then now() end, resend_at = null where id = $1""",
                task_id,
                status,
                result,
                json.dumps(details or {}),
                finished,
            )
            if finished:
                await db.execute("delete from unpushed_work where task_id in (select id from tasks where agent_id = $1)", lock.agent_id)
            await _set_status(db, lock, agent_status)
            if following:
                await _add(db, *following)
            if read:
                await _mark_read(db, [read])
            to_send = [await _deliver(db, message) for message in tell]
            if finished and agent_status != "working":  # a manager is still working until close()
                if next_task := await _task_from_mail(db, lock.agent_id):
                    to_send.append(next_task)
                await _close_request(db, lock.agent_id)
            return to_send

    async def close(self, lock: Lock) -> Task | None:
        async with self._holding(lock) as db:
            await _set_status(db, lock, "done")
            next_task = await _task_from_mail(db, lock.agent_id)
            await _close_request(db, lock.agent_id)
            return next_task

    async def set_failed_starts(self, lock: Lock, count: int) -> None:
        async with self._holding(lock) as db:
            await db.execute("update agents set failed_starts = $2 where id = $1", lock.agent_id, count)

    async def save_pull(self, pull: Pull, lock: Lock) -> None:
        async with self._holding(lock) as db:
            await db.execute(
                """insert into pull_requests (url, agent_id, repo, number, branch, commit, status, is_held, has_passed)
                   values ($1, $2, $3, $4, $5, $6, $7, $8, $9) on conflict (url) do update
                   set agent_id = excluded.agent_id, commit = excluded.commit, status = excluded.status, is_held = excluded.is_held,
                       has_passed = excluded.has_passed""",
                pull.url,
                pull.agent_id,
                pull.repo,
                pull.number,
                pull.branch,
                pull.commit,
                pull.status,
                pull.is_held,
                pull.has_passed,
            )

    async def pulls(self, request_id: str) -> list[Pull]:
        rows = await self.pool.fetch(
            f"select {PULL} from pull_requests where agent_id in (select id from agents where request_id = $1) order by created_at, url",
            request_id,
        )
        return [_pull(row) for row in rows]

    async def due_pulls(self, every: float) -> list[Pull]:
        rows = await self.pool.fetch(
            f"""update pull_requests set looked_at = now() where url in (
                    select url from pull_requests
                    where status = 'open'
                    and not (select is_stopped from requests join agents on request_id = requests.id where agents.id = agent_id)
                    and (looked_at is null or looked_at <= now() - make_interval(secs => $1))
                    for update skip locked)
                returning {PULL}""",
            every,
        )
        return [_pull(row) for row in rows]

    async def update_pull(self, pull: Pull, told_before: list[str], tell: Sequence[Message] = ()) -> list[Task | Message]:
        async with self._changing() as db:
            await _keep(db, *(message.recipient for message in tell))
            changed = await db.fetchval(
                """update pull_requests set status = $2, told = $3::jsonb, failed_rounds = $4
                   where url = $1 and status = 'open' and told = $5::jsonb returning true""",
                pull.url,
                pull.status,
                json.dumps(pull.told),
                pull.failed_rounds,
                json.dumps(told_before),
            )
            return [await _deliver(db, message) for message in tell] if changed else []

    async def follow_pull(self, followed: FollowedPull) -> bool:
        return bool(
            await self.pool.fetchval(
                "insert into followed_pulls (conversation, url, person) values ($1, $2, $3) on conflict do nothing returning true",
                followed.conversation,
                followed.url,
                followed.person,
            )
        )

    async def followed_pulls(self, conversation: str) -> list[FollowedPull]:
        rows = await self.pool.fetch("select * from followed_pulls where conversation = $1 order by created_at, url", conversation)
        return [_followed(row) for row in rows]

    async def due_followed(self, every: float) -> list[FollowedPull]:
        rows = await self.pool.fetch(
            """update followed_pulls set looked_at = now() where (conversation, url) in (
                   select conversation, url from followed_pulls
                   where looked_at is null or looked_at <= now() - make_interval(secs => $1)
                   for update skip locked)
               returning *""",
            every,
        )
        return [_followed(row) for row in rows]

    async def update_followed(self, followed: FollowedPull) -> None:
        await self.pool.execute(
            "update followed_pulls set told = $3::jsonb where conversation = $1 and url = $2",
            followed.conversation,
            followed.url,
            json.dumps(followed.told),
        )

    async def unfollow_pull(self, conversation: str, url: str) -> None:
        await self.pool.execute("delete from followed_pulls where conversation = $1 and url = $2", conversation, url)

    async def main_failures(self, repo: str) -> list[MainFailure]:
        rows = await self.pool.fetch(
            """select repo, number, jobs, request_id, extract(epoch from now() - created_at)::float8 as seconds_ago
               from main_failures where repo = $1 order by number desc""",
            repo,
        )
        return [MainFailure(**{**dict(row), "jobs": [FailedJob(*job) for job in json.loads(row["jobs"])]}) for row in rows]

    async def start_for_failure(self, failure: MainFailure, manager: Agent, task: Task, conversation: str | None = None) -> bool:
        with contextlib.suppress(asyncpg.UniqueViolationError):  # raised past the transaction, so all of it is undone
            async with self._changing() as db:
                await _create_request(db, task.instructions, manager, task, conversation, by_itself=True)
                await _add_failure(db, failure)
                return True
        return False

    async def tell_about_failure(self, failure: MainFailure, message: Message) -> Task | Message | None:
        with contextlib.suppress(asyncpg.UniqueViolationError):
            async with self._changing() as db:
                await _keep(db, message.recipient)
                to_send = await _deliver(db, message)
                await _add_failure(db, failure)
                return to_send
        return None

    async def start_run(self, run: Run, lock: Lock) -> None:
        async with self._holding(lock) as db:
            await db.execute(
                """insert into runs (id, agent_id, task_id, role, version, about, machine, max_usd, max_seconds)
                   values ($1, $2, $3, $4, $5, $6, $7, $8::float8, $9::float8)""",
                run.id,
                run.agent_id,
                run.task_id,
                run.role,
                run.version,
                run.about,
                run.machine,
                run.max_usd,
                run.max_seconds,
            )

    async def end_run(self, run_id: str, result: RunResult, cost_usd: float | None, error: str = "", *, lock: Lock) -> None:
        async with self._holding(lock) as db:
            await db.execute(
                "update runs set ended_at = now(), result = $2, cost_usd = $3::float8, error = $4 where id = $1",
                run_id,
                result,
                cost_usd,
                error,
            )

    async def add_review(self, run: Run) -> None:
        await self.pool.execute(
            """insert into runs (id, role, version, about, machine, started_at, ended_at, result, cost_usd, error, max_usd, max_seconds)
               values ($1, $2, $3, $4, $5, $6, now(), $7, $8::float8, $9, $10::float8, $11::float8)""",
            run.id,
            run.role,
            run.version,
            run.about,
            run.machine,
            run.started_at,
            run.result,
            run.cost_usd,
            run.error,
            run.max_usd,
            run.max_seconds,
        )

    async def save_session(self, lock: Lock, part: str, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        async with self._holding(lock) as db:
            last = await db.fetchval("select max(position) from session_entries where agent_id = $1 and part = $2", lock.agent_id, part)
            await db.execute(
                """insert into session_entries (agent_id, part, position, entry_id, entry)
                   select $1, $2, $3 + number, entry_id, entry from unnest($4::text[], $5::json[]) with ordinality as t(entry_id, entry, number)
                   on conflict do nothing""",
                lock.agent_id,
                part,
                last or 0,
                [None if entry.get("uuid") is None else str(entry["uuid"]) for entry in entries],
                [json.dumps(entry, separators=(",", ":")) for entry in entries],
            )

    async def load_session(self, agent_id: str, part: str) -> list[dict[str, Any]] | None:
        rows = await self.pool.fetch(
            "select entry from session_entries where agent_id = $1 and part = $2 order by position", agent_id, part
        )
        return [json.loads(row["entry"]) for row in rows] or None

    async def keep_unpushed(self, lock: Lock, task_id: str, repo: str, bundle: bytes) -> None:
        async with self._holding(lock) as db:
            await db.execute(
                """insert into unpushed_work (task_id, repo, bundle) values ($1, $2, $3)
                   on conflict (task_id, repo) do update set bundle = excluded.bundle, saved_at = now()""",
                task_id,
                repo,
                bundle,
            )

    async def unpushed(self, task_id: str) -> dict[str, bytes]:
        rows = await self.pool.fetch(
            """select distinct on (repo) repo, bundle from unpushed_work join tasks on tasks.id = task_id
               where task_id = $1 or (details ? 'stopped' and agent_id = (select agent_id from tasks where id = $1))
               order by repo, task_id = $1 desc, saved_at desc""",
            task_id,
        )
        return {row["repo"]: row["bundle"] for row in rows}

    async def session_parts(self, agent_id: str) -> list[str]:
        rows = await self.pool.fetch("select distinct part from session_entries where agent_id = $1 order by part", agent_id)
        return [row["part"] for row in rows]

    async def messages(self, request_ids: list[str]) -> list[Message]:
        rows = await self.pool.fetch(
            f"select {MESSAGE} from messages where request_id = any($1::text[]) order by created_at, id", request_ids
        )
        return [_message(row) for row in rows]

    async def last_entries(self, agent_ids: list[str], count: int) -> dict[str, list[dict[str, Any]]]:
        rows = await self.pool.fetch(
            """select wanted.id, last.entry from unnest($1::text[]) as wanted(id) cross join lateral
                   (select position, entry from session_entries where agent_id = wanted.id and part = $2 order by position desc limit $3) as last
               order by wanted.id, last.position""",
            agent_ids,
            MAIN,
            count,
        )
        entries: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            entries.setdefault(row["id"], []).append(json.loads(row["entry"]))
        return entries

    @contextlib.asynccontextmanager
    async def _changing(self) -> AsyncIterator[asyncpg.Connection]:
        async with self.pool.acquire() as db, db.transaction():
            yield db

    async def aclose(self) -> None:
        await self.pool.close()


async def _create_request(
    db: asyncpg.Connection, text: str, manager: Agent, task: Task, conversation: str | None, by_itself: bool, model: str | None = None
) -> bool:
    is_new = await db.fetchval(
        """insert into requests (id, text, conversation, by_itself, model) values ($1, $2, $3, $4, $5)
           on conflict (id) do nothing returning true""",
        manager.request_id,
        text,
        conversation,
        by_itself,
        model,
    )
    if is_new:
        await _add(db, manager, task)
    return bool(is_new)


def _followed(row: asyncpg.Record) -> FollowedPull:
    return FollowedPull(row["conversation"], row["url"], row["person"], json.loads(row["told"] or "null"))


async def _add_failure(db: asyncpg.Connection, failure: MainFailure) -> None:
    await db.execute(
        "insert into main_failures (repo, number, jobs, request_id) values ($1, $2, $3::jsonb, $4)",
        failure.repo,
        failure.number,
        json.dumps(failure.jobs),
        failure.request_id,
    )


async def _add(db: asyncpg.Connection, agent: Agent, task: Task) -> None:
    await db.execute(
        """insert into agents (id, request_id, manager_id, role, name, branch)
           values ($1, $2, $3, $4, $5, $6) on conflict (id) do nothing""",
        agent.id,
        agent.request_id,
        agent.manager_id,
        agent.role,
        agent.name,
        agent.branch,
    )
    await _add_task(db, task)


async def _add_task(db: asyncpg.Connection, task: Task) -> None:
    await db.execute(
        "insert into tasks (id, agent_id, instructions, details) values ($1, $2, $3, $4::jsonb)",
        task.id,
        task.agent_id,
        task.instructions,
        json.dumps(task.details),
    )


async def _add_message(db: asyncpg.Connection, message: Message) -> None:
    await db.execute(
        """insert into messages (id, request_id, sender, recipient, text, expects_reply, options, model)
           values ($1, $2, $3, $4, $5, $6, $7::jsonb, $8)""",
        message.id,
        message.request_id,
        message.sender,
        message.recipient,
        message.text,
        message.expects_reply,
        json.dumps(message.options),
        message.model,
    )
    for position, file in enumerate(message.files):
        await db.execute(
            "insert into sent_files (message_id, position, name, content) values ($1, $2, $3, $4)",
            message.id,
            position,
            file.name,
            file.content,
        )


async def _mark_read(db: asyncpg.Connection, message_ids: list[str]) -> None:
    await db.execute("update messages set read_at = now() where id = any($1::text[]) and read_at is null", message_ids)


async def _keep(db: asyncpg.Connection, *agent_ids: str) -> None:
    """Lock the agents' rows, always in the same order, so that two agents who write to each other do not wait for each other."""
    await db.execute("select from agents where id = any($1::text[]) order by id for no key update", agent_ids)


async def _has_open_task(db: asyncpg.Connection, agent_id: str) -> bool:
    return await db.fetchval("select exists (select from tasks where agent_id = $1 and finished_at is null)", agent_id)


async def _deliver(db: asyncpg.Connection, message: Message) -> Task | Message:
    await _add_message(db, message)
    status = await db.fetchval("select status from agents where id = $1", message.recipient)
    # A manager without an open task that is still "working" is about to close, and finds the message then.
    if status is None or status == "working" or await _has_open_task(db, message.recipient):
        return message
    return await _make_task(db, message)


async def _task_from_mail(db: asyncpg.Connection, agent_id: str) -> Task | None:
    """The oldest message that came too late for the work that just ended. The agent reads the others during this next task."""
    row = await db.fetchrow(
        f"select {MESSAGE} from messages where recipient = $1 and read_at is null order by created_at limit 1", agent_id
    )
    if row is None or await _has_open_task(db, agent_id):
        return None
    return await _make_task(db, _message(row))


async def _make_task(db: asyncpg.Connection, message: Message) -> Task:
    earlier = await db.fetch(f"select {TASK} from tasks where agent_id = $1 order by created_at", message.recipient)
    task = message.as_task([_task(row) for row in earlier])
    await _add_task(db, task)
    await db.execute("update messages set sent_at = now(), read_at = now() where id = $1", message.id)
    request_id = await db.fetchval("update agents set status = 'waiting' where id = $1 returning request_id", message.recipient)
    await db.execute("update requests set status = 'working', finished_at = null where id = $1 and status = 'done'", request_id)
    return task


async def _close_request(db: asyncpg.Connection, agent_id: str) -> None:
    """An agent that went on after its request was done has finished: the request is done again, unless somebody else is still at it."""
    request_id = await db.fetchval(
        "select id from requests where id = (select request_id from agents where id = $1) for no key update", agent_id
    )
    await db.execute(
        """update requests set status = 'done', finished_at = now() where id = $1 and status <> 'done'
           and exists (select from agents where request_id = $1 and manager_id is null and status = 'done')
           and not exists (select from tasks join agents on agents.id = agent_id where request_id = $1 and tasks.finished_at is null)""",
        request_id,
    )


async def _members(db: asyncpg.Connection, which: str, value: Any) -> list[Member]:
    agents = await db.fetch(f"select {AGENT} from agents where {which} order by created_at, id", value)
    ids = [row["id"] for row in agents]
    latest: dict[str, Task] = {}
    still_open: set[str] = set()
    runs: dict[str, list[Run]] = {agent_id: [] for agent_id in ids}
    for row in await db.fetch(f"select {TASK} from tasks where agent_id = any($1::text[]) order by created_at", ids):
        task = latest[row["agent_id"]] = _task(row)
        if not task.is_finished:
            still_open.add(task.agent_id)
    for row in await db.fetch(f"select {RUN} from runs where agent_id = any($1::text[]) order by started_at, id", ids):
        runs[row["agent_id"]].append(Run(**dict(row)))
    return [Member(_agent(row), latest[row["id"]], row["id"] in still_open, runs[row["id"]]) for row in agents]


async def _at_work(db: asyncpg.Connection) -> list[AtWork]:
    rows = await db.fetch(
        """select agents.id, place, tasks.details -> 'files' as files from agents
           left join tasks on agent_id = agents.id and tasks.status = 'working' and finished_at is null and place <> 'turn'
           where place is not null and locked_until > now()"""
    )
    return [AtWork(row["id"], row["place"], json.loads(row["files"] or "null") or []) for row in rows]


async def _set_place(db: asyncpg.Connection, lock: Lock, place: Place | None) -> None:
    await db.execute("update agents set place = $2 where id = $1", lock.agent_id, place)


async def _mark_crashed(db: asyncpg.Connection, agent_id: str, held_until: datetime | None = None) -> None:
    """It ended now or, when its machine vanished, by the time that machine's lock ran out."""
    await db.execute(
        """update runs set result = 'crashed', ended_at = greatest(started_at, least(now(), $2::timestamptz))
           where agent_id = $1 and result is null""",
        agent_id,
        held_until,
    )


async def _set_status(db: asyncpg.Connection, lock: Lock, status: Status) -> None:
    """The request follows its first manager."""
    agent = await db.fetchrow("update agents set status = $2 where id = $1 returning request_id, manager_id", lock.agent_id, status)
    if agent["manager_id"] is None:
        await db.execute(
            "update requests set status = $2, finished_at = case when $2 = 'done' then now() end where id = $1",
            agent["request_id"],
            status,
        )


async def open_records(url: str, schema: str, lock_seconds: float = LOCK_SECONDS, *, only_look: bool = False) -> PostgresRecords:
    """Connect, and bring the project's tables up to date. Each project has a schema of its own.

    The schema's comment says which schema.sql it has. Without a change the tables are left alone, because changing
    one waits for everybody who uses it, and makes them wait.

    With ``only_look`` the database refuses every change, and the tables stay as they are.
    """
    settings = {"search_path": f'"{schema}"'} | ({"default_transaction_read_only": "on"} if only_look else {})
    try:
        pool = await asyncpg.create_pool(url, min_size=1, max_size=MOST_CONNECTIONS, timeout=CONNECT_SECONDS, server_settings=settings)
    except (OSError, TimeoutError, ValueError, asyncpg.PostgresError) as e:
        raise RecordsUnavailable(
            "Cannot reach Postgres. Start one with `vd dev-server`, or pass --database / set VD_DATABASE. "
            f"({type(e).__name__}: {str(e) or 'no answer'})"
        ) from e
    if only_look:
        if await pool.fetchval("select to_regclass('requests')") is None:
            await pool.close()
            raise RecordsUnavailable("This project has no records yet. Start its agents first, with `vd run`.")
        return PostgresRecords(pool, lock_seconds)
    tables = (resources.files("vdept") / "records" / "schema.sql").read_text()
    version = hashlib.sha256(tables.encode()).hexdigest()[:12]
    try:
        async with pool.acquire() as db, db.transaction():
            await db.execute("select pg_advisory_xact_lock(hashtext($1))", f"vd tables of {schema}")  # one machine at a time
            await db.execute(f'create schema if not exists "{schema}"')
            if await db.fetchval("select obj_description(to_regnamespace($1), 'pg_namespace')", f'"{schema}"') != version:
                await db.execute(tables)
                await db.execute(f"comment on schema \"{schema}\" is '{version}'")
    except (OSError, TimeoutError, asyncpg.PostgresError) as e:
        await pool.close()
        raise RecordsUnavailable(f"Cannot create VD's tables in Postgres. ({type(e).__name__}: {e})") from e
    return PostgresRecords(pool, lock_seconds)
