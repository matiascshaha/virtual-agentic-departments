-- The central record of all work (R48). docs/database.md explains each table.

create table if not exists requests (
    id text primary key,
    text text not null,
    status text not null default 'working' check (status in ('working', 'blocked', 'done')),
    created_at timestamptz not null default now(),
    finished_at timestamptz
);

create table if not exists agents (
    id text primary key,
    request_id text not null references requests,
    manager_id text references agents,
    role text not null,
    name text not null default '',
    status text not null default 'waiting' check (status in ('waiting', 'working', 'blocked', 'done')),
    branch text not null,
    base_branch text,
    failed_starts integer not null default 0,
    machine text,
    locked_until timestamptz,
    lock_number bigint not null default 0,
    created_at timestamptz not null default now()
);
create index if not exists agents_request_id on agents (request_id);
create index if not exists agents_manager_id on agents (manager_id);
create index if not exists agents_unfinished on agents (role) where status <> 'done';

create table if not exists tasks (
    id text primary key,
    agent_id text not null references agents,
    instructions text not null,
    details jsonb not null default '{}',
    status text not null default 'waiting' check (status in ('waiting', 'working', 'blocked', 'done')),
    result text not null default '',
    created_at timestamptz not null default now(),
    sent_at timestamptz,
    finished_at timestamptz
);
create index if not exists tasks_agent_id on tasks (agent_id, created_at);
create index if not exists tasks_unsent on tasks (created_at) where sent_at is null;
