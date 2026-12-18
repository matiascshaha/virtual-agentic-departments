"""The records in Postgres. Each method is one short transaction, so no row stays locked while an agent works.

Only the database's clock counts: the clocks of the machines can differ.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from importlib import resources
from typing import Any

import asyncpg

from .base import LOCK_SECONDS, RESEND_AFTER_SECONDS, Agent, Lock, LockLost, Member, Status, Task, TooManyOpen

MOST_CONNECTIONS = 4  # per process; they close again when idle
CONNECT_SECONDS = 5

AGENT = """id, request_id, role, branch, base_branch, manager_id, name, status, failed_starts,
    case when locked_until > now() then machine end as machine"""
TASK = "id, agent_id, instructions, details, status, result, sent_at is not null as is_sent, finished_at is not null as is_finished"


class RecordsUnavailable(Exception):
    """The database cannot be reached."""


def _agent(row: asyncpg.Record) -> Agent:
    return Agent(**dict(row))


def _task(row: asyncpg.Record) -> Task:
    return Task(**{**dict(row), "details": json.loads(row["details"])})


class PostgresRecords:
    def __init__(self, pool: asyncpg.Pool, lock_seconds: float = LOCK_SECONDS):
        self.pool, self.lock_seconds = pool, lock_seconds

    async def create_request(self, text: str, manager: Agent, task: Task) -> None:
        async with self.pool.acquire() as db, db.transaction():
            await db.execute("insert into requests (id, text) values ($1, $2)", manager.request_id, text)
            await _add(db, manager, task)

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
        async with self.pool.acquire() as db, db.transaction(isolation="repeatable_read", readonly=True):
            agents = await db.fetch(f"select {AGENT} from agents where manager_id = $1 order by created_at, id", manager_id)
            tasks = await db.fetch(
                f"select {TASK} from tasks where agent_id = any($1::text[]) order by created_at", [row["id"] for row in agents]
            )
        latest: dict[str, Task] = {}
        still_open: set[str] = set()
        for task in map(_task, tasks):
            latest[task.agent_id] = task
            if not task.is_finished:
                still_open.add(task.agent_id)
        return [Member(_agent(row), latest[row["id"]], row["id"] in still_open) for row in agents]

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

    async def take(self, agent_id: str, machine: str) -> Lock | None:
        number = await self.pool.fetchval(
            """update agents
               set machine = $2, locked_until = now() + make_interval(secs => $3), lock_number = lock_number + 1
               where id = $1 and (locked_until is null or locked_until <= now())
               returning lock_number""",
            agent_id,
            machine,
            self.lock_seconds,
        )
        return None if number is None else Lock(agent_id, number)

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
        await self.pool.execute("update agents set locked_until = null where id = $1 and lock_number = $2", lock.agent_id, lock.number)

    @contextlib.asynccontextmanager
    async def _holding(self, lock: Lock) -> AsyncIterator[asyncpg.Connection]:
        """A transaction in which the lock cannot change hands."""
        async with self.pool.acquire() as db, db.transaction():
            held = await db.fetchval(
                "select true from agents where id = $1 and lock_number = $2 and locked_until is not null for update",
                lock.agent_id,
                lock.number,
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

    async def begin(self, lock: Lock, task_id: str) -> None:
        async with self._holding(lock) as db:
            await db.execute("update tasks set status = 'working' where id = $1", task_id)
            await _set_status(db, lock, "working")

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
        async with self._holding(lock) as db:
            await db.execute(
                """update tasks set status = $2, result = $3, details = (details - 'failure') || $4::jsonb,
                   finished_at = case when $5 then now() end where id = $1""",
                task_id,
                status,
                result,
                json.dumps(details or {}),
                finished,
            )
            await _set_status(db, lock, agent_status)
            if following:
                await _add(db, *following)

    async def close(self, lock: Lock) -> None:
        async with self._holding(lock) as db:
            await _set_status(db, lock, "done")

    async def set_failed_starts(self, lock: Lock, count: int) -> None:
        async with self._holding(lock) as db:
            await db.execute("update agents set failed_starts = $2 where id = $1", lock.agent_id, count)

    async def aclose(self) -> None:
        await self.pool.close()


async def _add(db: asyncpg.Connection, agent: Agent, task: Task) -> None:
    await db.execute(
        """insert into agents (id, request_id, manager_id, role, name, branch, base_branch)
           values ($1, $2, $3, $4, $5, $6, $7) on conflict (id) do nothing""",
        agent.id,
        agent.request_id,
        agent.manager_id,
        agent.role,
        agent.name,
        agent.branch,
        agent.base_branch,
    )
    await db.execute(
        "insert into tasks (id, agent_id, instructions, details) values ($1, $2, $3, $4::jsonb)",
        task.id,
        agent.id,
        task.instructions,
        json.dumps(task.details),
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


async def open_records(url: str, schema: str, lock_seconds: float = LOCK_SECONDS) -> PostgresRecords:
    """Connect, and create the project's tables where they are missing. Each project has a schema of its own."""
    try:
        pool = await asyncpg.create_pool(
            url, min_size=1, max_size=MOST_CONNECTIONS, timeout=CONNECT_SECONDS, server_settings={"search_path": f'"{schema}"'}
        )
    except (OSError, TimeoutError, ValueError, asyncpg.PostgresError) as e:
        raise RecordsUnavailable(
            "Cannot reach Postgres. Start one with `vd dev-server`, or pass --database / set VD_DATABASE. "
            f"({type(e).__name__}: {str(e) or 'no answer'})"
        ) from e
    tables = (resources.files("vdept") / "records" / "schema.sql").read_text()
    try:
        async with pool.acquire() as db, db.transaction():
            await db.execute("select pg_advisory_xact_lock(hashtext($1))", f"vd tables of {schema}")  # one machine at a time
            await db.execute(f'create schema if not exists "{schema}"')
            await db.execute(tables)
    except (OSError, TimeoutError, asyncpg.PostgresError) as e:
        await pool.close()
        raise RecordsUnavailable(f"Cannot create VD's tables in Postgres. ({type(e).__name__}: {e})") from e
    return PostgresRecords(pool, lock_seconds)
