-- The central record of all work (R48). docs/database.md explains each table.

create table if not exists requests (
    id text primary key,
    text text not null,
    status text not null default 'working' check (status in ('working', 'blocked', 'done')),
    conversation text,
    created_at timestamptz not null default now(),
    finished_at timestamptz
);
alter table requests add column if not exists conversation text;  -- for a database from before this column
create index if not exists requests_conversation on requests (conversation, created_at);
alter table requests add column if not exists by_itself boolean not null default false;
alter table requests add column if not exists asked_at timestamptz;
alter table requests add column if not exists is_stopped boolean not null default false;
alter table requests add column if not exists stops integer not null default 0;
alter table requests add column if not exists resumed_by text;
alter table requests add column if not exists model text;  -- the one a person asked for. Null: each agent's own
alter table requests add column if not exists thread jsonb;
create index if not exists requests_thread_open on requests (created_at) where thread @> '{"is_open": true}';

create table if not exists goals (
    number integer primary key generated always as identity,
    text text not null,
    position integer not null,
    conversation text,
    source text unique,
    replies text[] not null default '{}',
    request_id text unique references requests,
    created_at timestamptz not null default now()
);

create table if not exists agents (
    id text primary key,
    request_id text not null references requests,
    manager_id text references agents,
    role text not null,
    name text not null default '',
    status text not null default 'waiting' check (status in ('waiting', 'working', 'blocked', 'done')),
    branch text not null,
    failed_starts integer not null default 0,
    machine text,
    locked_until timestamptz,
    lock_number bigint not null default 0,
    place text check (place in ('turn', 'task', 'waiting')),
    created_at timestamptz not null default now()
);
alter table agents add column if not exists place text check (place in ('turn', 'task', 'waiting'));  -- for a database from before it
alter table agents add column if not exists steps jsonb not null default '[]';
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
    tries integer not null default 0,
    created_at timestamptz not null default now(),
    sent_at timestamptz,
    finished_at timestamptz
);
alter table tasks add column if not exists tries integer not null default 0;  -- for a database from before it
create index if not exists tasks_agent_id on tasks (agent_id, created_at);
create index if not exists tasks_unsent on tasks (created_at) where sent_at is null;
alter table tasks add column if not exists resend_at timestamptz;
create index if not exists tasks_on_hold on tasks (resend_at) where resend_at is not null;

create table if not exists runs (
    id text primary key,
    agent_id text references agents,
    task_id text references tasks,
    role text not null,
    version text not null,
    about text not null default '',
    machine text not null,
    started_at timestamptz not null default now(),
    ended_at timestamptz,
    result text,
    error text not null default '',
    cost_usd numeric
);
create index if not exists runs_agent_id on runs (agent_id, started_at);
create index if not exists runs_task_id on runs (task_id);
alter table runs drop constraint if exists runs_result_check;  -- for a database from before 'stopped'
alter table runs add constraint runs_result_check check (result in ('done', 'blocked', 'failed', 'crashed', 'stopped'));
alter table runs add column if not exists max_usd numeric;
alter table runs add column if not exists max_seconds numeric;
create index if not exists runs_started_at on runs (started_at);

create table if not exists pull_requests (
    url text primary key,
    agent_id text not null references agents,
    repo text not null,
    number integer not null,
    branch text not null,
    commit text not null,
    status text not null default 'open' check (status in ('open', 'merged', 'closed')),
    is_held boolean not null default false,
    told jsonb not null default '[]',
    failed_rounds integer not null default 0,
    has_passed boolean not null default false,
    looked_at timestamptz,
    created_at timestamptz not null default now()
);
alter table pull_requests add column if not exists has_passed boolean not null default false;  -- for a database from before it
create index if not exists pull_requests_agent_id on pull_requests (agent_id);
create index if not exists pull_requests_open on pull_requests (created_at) where status = 'open';

-- jobs: a list of [workflow id, job name, run id].
create table if not exists main_failures (
    repo text not null,
    number integer not null,
    jobs jsonb not null,
    request_id text not null references requests,
    created_at timestamptz not null default now(),
    primary key (repo, number)
);
create index if not exists main_failures_request_id on main_failures (request_id);

create table if not exists messages (
    id text primary key,
    request_id text not null references requests,
    sender text not null,
    recipient text not null,
    text text not null,
    expects_reply boolean not null default false,
    created_at timestamptz not null default now(),
    sent_at timestamptz,
    read_at timestamptz
);
alter table messages add column if not exists options jsonb not null default '[]';
alter table messages add column if not exists model text not null default '';
create index if not exists messages_request_id on messages (request_id, created_at);
create index if not exists messages_unread on messages (recipient) where read_at is null;
create index if not exists messages_unsent on messages (created_at) where sent_at is null;

-- What an agent attached to a message for the person.
create table if not exists sent_files (
    message_id text not null references messages,
    position integer not null,
    name text not null,
    content bytea not null,
    primary key (message_id, position)
);

-- Pull requests that a person asked to hear about, by conversation. told: null until the first look at GitHub.
create table if not exists followed_pulls (
    conversation text not null,
    url text not null,
    person text,
    told jsonb,
    looked_at timestamptz,
    created_at timestamptz not null default now(),
    primary key (conversation, url)
);

-- Where VD reads what nobody tagged it in: a channel, or the thread under a message that it passed on or asked about.
create table if not exists listening (
    conversation text primary key,
    state jsonb not null,
    created_at timestamptz not null default now()
);

-- json, not jsonb: entries are kept as Claude wrote them, and jsonb refuses some text that tool output can hold.
create table if not exists session_entries (
    agent_id text not null references agents,
    part text not null,
    position integer not null,
    entry_id text,
    entry json not null,
    created_at timestamptz not null default now(),
    primary key (agent_id, part, position)
);
create unique index if not exists session_entries_once on session_entries (agent_id, part, entry_id) where entry_id is not null;

-- A worker's commits and changed files that are not pushed yet, as a git bundle. Deleted once the task is finished.
create table if not exists unpushed_work (
    task_id text not null references tasks,
    repo text not null,
    bundle bytea not null,
    saved_at timestamptz not null default now(),
    primary key (task_id, repo)
);

-- One row at most: the last time the usage limit of the Claude plan was reached.
create table if not exists plan_limit (
    is_only boolean primary key default true check (is_only),
    paused_until timestamptz not null,
    told_reset_at timestamptz not null
);

-- What a person attached to their messages, by conversation: a goal has files before it has a request.
create table if not exists files (
    conversation text not null,
    id text not null,
    name text not null,
    content bytea not null,
    created_at timestamptz not null default now(),
    primary key (conversation, id)
);
