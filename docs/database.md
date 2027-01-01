# Database design

**Status: designed on Dec 18. Steps 1 to 4 of section 7 are built: every table, and the locks.
What section 6 lists stays in NATS.** This is how VD keeps its records in Postgres (R48). See [Design](design.md) for the runtime flow and [Design decisions](design.md#design-decisions) for choices and rationale. R-numbers point to [Requirements](requirements.md).

In short:

- **Five tables hold the work:** what was asked, who is on it, what each agent was told to do, what
  happened each time, and who said what to whom. A sixth holds the sessions: each agent's memory.
  Five more hold the pull requests that wait, those that people follow, the goals that have not started yet, the work that is not pushed yet
  and the files people attached.
- **NATS is the doorbell, Postgres is the notebook.** A NATS message says that something happened.
  The database says how things stand now. If a message is out of date, the database is right.
- **An agent is not a machine.** `worker-1a2b3c4d5e` is an identity that a machine takes on while it works. If
  the machine dies, another one takes the same identity and goes on with the same memory.
- **VD's code writes every row and makes every id, not the AI,** so records cannot be forgotten or
  made up.

## 1. What lives where

Related decisions include [D03](design.md#d03), [D04](design.md#d04), [D58](design.md#d58).

| Place | What it holds |
| --- | --- |
| Postgres | Goals, requests, agents, tasks, runs, messages, locks, sessions, copies of work that is not pushed yet, attached files, pull requests that people follow |
| NATS | Messages on their way: the queue of each role, and the inbox of each agent |
| Git | Code, each manager's plan, and the roles (`agents/*.md`) |

There is no table for roles. A role is a file in `agents/`, and a copy of it in the database could
differ from the file. There is no table for teams either: a team is every agent with the same
manager.

Each project has its own Postgres schema, such as `vd_my_dept`, so several projects can share one
database. VD creates the tables when it connects, and adds what a new version needs. The schema's comment
says which version the tables have, so that a machine leaves them alone when nothing changed.

## 2. The tables

```mermaid
erDiagram
    goals |o--o| requests : "becomes"
    requests ||--|{ agents : "is worked on by"
    agents |o--o{ agents : "manages"
    agents ||--o{ tasks : "is given"
    agents ||--o{ runs : "does"
    tasks |o--o{ runs : "is tried in"
    requests ||--o{ messages : "has"
    requests ||--o{ main_failures : "is started by"
    agents ||--o{ session_entries : "remembers in"
    tasks ||--o{ unpushed_work : "has a copy in"
    messages ||--o{ sent_files : "comes with"
```

**Figure 1:** A request has agents. Agents have tasks, and each try at a task is a run. An agent's
session is its memory across runs.

### `requests`: what did the person ask for?

| Column | Example | Meaning |
| --- | --- | --- |
| `id` | `req-42` | |
| `text` | Build the payments page | What the person wrote |
| `status` | `working` | `working`, `blocked` or `done` |
| `conversation` | `terminal:my-mac:/Users/me/shop` | Where the person wrote it (section 5) |
| `by_itself` | `true` | Nobody asked for it at that moment: it came from the backlog, a schedule or an event. Such a request waits at the daily limit (R62) |
| `asked_at` | | When the person last wrote to one of its agents. After that, it does not wait at the limit that day |
| `is_stopped` | `false` | The person stopped it (R68), and has not written to it since |
| `stops` | `1` | How often it was stopped |
| `resumed_by` | `msg-1` | The person's message after which it went on |
| `model` | `claude-sonnet-5-6` | The model a person picked for its agents (R74). Empty: the one in each agent's file |
| `thread` | `{"person": "U1", "is_open": true, "ts": "9.1"}` | What the Slack adapter keeps about its thread: who wrote last, and its checklist (R67) |
| `created_at`, `finished_at` | | |

### `goals`: what comes next?

The backlog (R61). A goal becomes a request when it starts. It is on the list until that request is done.

| Column | Example | Meaning |
| --- | --- | --- |
| `number` | `12` | Counted by the database: short, because people type it. Numbers can be skipped |
| `text` | Add refunds | What the person wrote, and what they added in its thread |
| `position` | `3` | Its place in the list |
| `conversation` | `slack:T1:D1:1.0` | Becomes the request's (section 5) |
| `source` | `msg-D1-1.0` | The Slack message that added it, so that one that Slack sends twice adds one goal |
| `replies` | `{msg-D1-1.1}` | The Slack messages that added to its text, for the same reason |
| `request_id` | `req-42` | Empty until it starts |
| `created_at` | | |

### `agents`: who is on it?

| Column | Example | Meaning |
| --- | --- | --- |
| `id` | `worker-1a2b3c4d5e` | The role and a random ending, made by VD |
| `request_id` | `req-42` | |
| `manager_id` | `manager-9f8e7d6c5b` | The agent that started it. Empty for the request's first manager |
| `role` | `worker` | The role file |
| `name` | `api` | A label from its manager, for people to read. It may be empty, and nothing looks an agent up by it |
| `status` | `working` | `waiting`, `working`, `blocked` or `done` |
| `branch` | `req-42/api-1a2b3c4d5e` | Where its code goes, each agent's its own. A manager's plan is in a folder of the same name |
| `machine`, `locked_until`, `lock_number` | | The lock (section 4) |
| `place` | `task` | Its place among the agents at work (R64): `turn` for a manager, `task` for a worker, `waiting` for a worker that waits for an answer. Empty otherwise. It counts only while the lock is held |
| `steps` | `[{"name": "Cart", "status": "done"}]` | The steps in a manager's plan, as it was last pushed (R67) |
| `failed_starts` | `0` | How often in a row a manager's workspace could not be prepared |
| `created_at` | | |

Managers and workers share this table: they need the same columns, and a manager can have a manager.

The id says nothing about the work, because everything else is a column. Branches and plan folders keep a readable name, such as `req-42/payments-1a2b3c4d5e`, since
people see those on GitHub.

### `tasks`: what was each one told to do?

| Column | Example | Meaning |
| --- | --- | --- |
| `id` | `task-1` | |
| `agent_id` | `worker-1a2b3c4d5e` | One agent can get several tasks |
| `instructions` | Build an API with two endpoints | The manager's own words |
| `details` | `{"criteria": ["Both return 200"], "repos": ["backend"], "files": ["backend/app"]}` | The rest of the form |
| `status` | `done` | `waiting`, `working`, `blocked` or `done` |
| `result` | Added two endpoints | What the agent reported |
| `tries` | `1` | How often a worker started on it. A pause at the plan's limit sets it back to 1 |
| `resend_at` | | Set while the task is on hold at the daily limit (R62), then when to send it again |
| `created_at`, `sent_at`, `finished_at` | | `sent_at` is empty until the message has gone out |

A field gets its own column only if VD searches by it. Everything else goes in `details`, so the
table does not grow a column each time the form does. A scope that a manager hands to another
manager is also a task, and so is the person's request, for its first manager.

### `plan_limit`: are the agents paused?

At most one row: the last time the usage limit of the Claude plan was reached (R64). `paused_until` is when the agents try
again, and `told_reset_at` is the reset time that the person was told about, so that they hear of each limit once.

### `runs`: what happened each time, and what did it cost?

| Column | Example | Meaning |
| --- | --- | --- |
| `id` | `run-2` | One row each time Claude is started, so a failed try and its retry are two |
| `agent_id`, `task_id` | | `task_id` is empty when a manager reads a message or a report. Both are empty for the reviewer (R40) and for reading a Slack channel (R79), which belong to no request |
| `role`, `version` | `worker`, `a1b36bc4d5e6` | The role file, and which version of it. The version is git's own name for the content, so `git log --find-object=a1b36bc4d5e6` finds the commit. For reading a channel it is the model |
| `about` | `code review` | Empty for an agent's ordinary run. `code review` when it reviewed the agent's change (R50), the address of the pull request for the reviewer, or `reading a channel` |
| `machine` | `pod-c` | |
| `started_at`, `ended_at` | | No `ended_at` means that it is still running, or that it crashed and nobody has taken over yet |
| `result` | `done` | Empty while it runs, then `done`, `blocked`, `failed`, `crashed` or `stopped` (by the person, R68) |
| `error` | `overloaded` | Why it failed |
| `cost_usd` | `0.80` | Empty when unknown, never 0: Claude reports the cost at the end, so a crash loses it |
| `max_usd`, `max_seconds` | `5`, `1800` | Its own limits. They give an estimate for today's spending when `cost_usd` is empty |

The cost is Claude Code's own estimate: the tokens at API prices. It reports a total for the whole
session, so VD takes off what the session had cost before the run. With a Claude plan it is not a bill.

A crashed machine cannot write its own last line. The next machine that takes the lock marks the
unfinished run as `crashed`, and as ended when the old lock ran out. A machine that is told to stop in the middle of a run marks it itself.

The version is on the run and not on the agent, because the role file can change between two runs
of the same agent.

**A code review is a run too,** of the agent whose change it reviews, so that its cost is counted.

### `pull_requests`: what waits to be merged?

| Column | Example | Meaning |
| --- | --- | --- |
| `url` | `https://github.com/acme/backend/pull/7` | |
| `agent_id` | `worker-1a2b3c4d5e` | The agent that hears what is found on it |
| `repo`, `number`, `branch` | `backend`, `7` | |
| `commit` | | The last one that passed the checks and the code review, or that a manager let through. The next review looks only at what is newer |
| `status` | `open` | `open`, `merged` or `closed`, as GitHub last said |
| `is_held` | `false` | VD made it a draft, because what was pushed last did not pass |
| `has_passed` | `true` | Whether that commit passed. `false` when a manager let it through |
| `told` | `["failing:1f3a..."]` | The news that was told, so that each piece is told once. While VD merges (R40), also its own notes, such as `for-person` |
| `failed_rounds` | `0` | How often in a row something was found wrong. After 3, the manager decides |
| `looked_at`, `created_at` | | Every manager's machine looks, but each pull request is due only once a minute |

Repos that are not on GitHub have none.

### `followed_pulls`: which pull requests does a thread want to hear about?

One row for each pull request that a person asked to follow in Slack (R75). It is deleted when the pull request is merged or closed, or the person
ends it.

| Column | Example | Meaning |
| --- | --- | --- |
| `conversation`, `url` | `slack:T1:D1:1.0` | Where the news goes, and the pull request |
| `person` | `U1` | Who asked, to tag them when a check fails |
| `told` | `["checks:1f3a...:passed"]` | The news that was told. Empty until the first look |
| `looked_at`, `created_at` | | Due once a minute, as in `pull_requests` |

### `listening`: where does VD read what nobody tagged it in?

One row for a Slack channel where someone turned it on (R79), and one for each message of it that VD passed on to another thread or asked about.

| Column | Example | Meaning |
| --- | --- | --- |
| `conversation` | `slack:T1:C1:` | The channel, or with a time at the end the message in it |
| `state` | `{"until": "1.0", "todo": []}` | The last message that was read, what VD decided and has not done yet, and the exact `commands` after that last message that are done. For a message also its text, where it went (`passed_to`) and the other messages that went along (`with`) |
| `created_at` | | |

### `main_failures`: when did a failing main put us to work?

| Column | Example | Meaning |
| --- | --- | --- |
| `repo`, `number` | `backend`, 3 | Together the key. The number counts up for each repo, so only one machine can save the next one |
| `jobs` | `[[456931515, "Test (macos-latest)", 49894254573]]` | What failed: the workflow, the job and the run on GitHub. An empty name is the workflow file itself |
| `request_id` | `req-42` | The request that was started, or whose manager was told again |
| `created_at` | | At most 3 in 24 hours for each repo (R63) |

### `messages`: who said what to whom?

| Column | Example | Meaning |
| --- | --- | --- |
| `id`, `request_id` | `msg-1`, `req-42` | |
| `sender`, `recipient` | | An agent's id, or `person` |
| `text` | Use Postgres instead | |
| `expects_reply` | `true` | Whether the sender waits for an answer, and did not only tell something |
| `options` | `["Euros", "Dollars"]` | Answers the person can choose from (R69) |
| `model` | `claude-opus-5-6` | The model that wrote it (R74). Empty when VD or a person did |
| `created_at`, `sent_at`, `read_at` | | `sent_at` works as in `tasks`. `read_at` stops the same message from being shown twice. It stays empty for a message to the person, since VD cannot know |

This covers messages between agents, questions to the person, and the person's answers and
follow-ups. A finished task's report is not repeated here: it is in `tasks.result`.

A NATS message to an agent holds only the message's id. One to the person also holds the text, because the
program that shows it may not have the database.

**A message counts as read once the turn that saw it has succeeded.** When that turn ends the request, both are
saved in one step. So a crash never leaves a message marked as read with its work lost.

### `session_entries`: what does each agent remember?

See [D03](design.md#d03) for why sessions live alongside work records.

A session is the record of everything an agent and Claude said and did (R32). VD loads it when the
agent gets more work, so the agent remembers the earlier work on any machine. An agent has one
session, stored as many entries.

| Column | Example | Meaning |
| --- | --- | --- |
| `agent_id` | `worker-1a2b3c4d5e` | Whose memory it is |
| `part` | `main` | `main`, or one of the helper agents that Claude started itself |
| `position` | `17` | The order of the entries |
| `entry_id` | | Claude's own id for the entry, so that a repeated save adds nothing twice |
| `entry` | `{"type": "assistant", ...}` | The entry, exactly as Claude wrote it |
| `created_at` | | |

Before step 4, NATS kept each session as one file, and every save rewrote all of it, which got slower as
it grew. With one row per entry, a save only adds the new rows. People would rarely read this
table, and it will be by far the largest.

- **Only the machine that holds the agent's lock can add to its session.** A machine that lost the lock
  could otherwise go on writing into the memory of the agent another machine now is.
- **An entry is stored as plain JSON, not `jsonb`.** `jsonb` refuses some text that a tool's output can
  hold, such as a zero byte from a binary file, and that entry would be lost. Nothing searches inside entries.
- **Sessions that NATS kept before step 4 were not copied over.** An agent that was in the middle of a
  request when VD was upgraded starts again without its memory.

### `sent_files`: what did an agent send along?

One row for each file that an agent attached to a message for the person (R71). `vd slack` puts them in the thread.

| Column | Example | Meaning |
| --- | --- | --- |
| `message_id`, `position` | `msg-1`, `0` | The message, and the file's place in it |
| `name` | `page.png` | |
| `content` | | At most 20 MB |

### `unpushed_work`: what would a crash lose?

The last copy of what a worker has not pushed yet, one row for each repo of its task (R35). The next try starts from it.

| Column | Example | Meaning |
| --- | --- | --- |
| `task_id`, `repo` | `task-1`, `backend` | |
| `bundle` | | A git bundle: the commits that the remote does not have, and one on top with the files that were not committed. At most 50 MB |
| `saved_at` | | |

Only the machine that holds the agent's lock can write it. It is deleted in the step that finishes the task. When a person stops
the task (R68), it stays until the agent finishes its next one, which starts from it.

### `files`: what did people attach?

One row for each file that a person attached to a message in Slack (R70). VD copies them into the workspace of each agent on the request.

| Column | Example | Meaning |
| --- | --- | --- |
| `conversation`, `id` | `slack:T1:D1:1.0`, `F1` | Where it was written, because a goal has files before it has a request, and Slack's id for the file |
| `name` | `bug.png` | |
| `content` | | At most 20 MB |
| `created_at` | | |

## 3. From a request to a result

1. The person sends a request. VD saves the request, its manager and its task together, then rings the
   doorbell: it sends a NATS message with their ids.
2. A free machine takes the message, takes the manager's lock and becomes that manager.
3. The manager splits the work. For each piece, VD saves an agent and a task together, then sends a
   message:

   ```json
   {"type": "task.assigned", "request_id": "req-42", "agent_id": "worker-1a2b3c4d5e", "task_id": "task-1"}
   ```

4. A free machine takes the message, takes the agent's lock and reads the task. VD puts the prompt
   together from the role file and the task's row. The prompt itself is never in the message.
5. The worker finishes. VD saves the result, tells the manager, and only then tells NATS that the
   message is handled.

**Whatever crashes, the work goes on:**

| What goes wrong | What happens |
| --- | --- |
| VD saves a task or a message, then crashes before it sends it | `sent_at` is still empty. Running managers look for such rows every 10 seconds and send them |
| The message is sent twice | The second machine finds the task done, or the agent locked, and does not do it again |
| The worker's machine crashes | NATS hears nothing for 60 seconds and gives the message to another machine, which becomes the same agent |
| The worker saves its result, then crashes before it tells the manager | The message comes back. The next machine sees that the task is done, tells the manager again, and stops there |

## 4. Locks: one machine per agent

Related decisions include [D01](design.md#d01), [D02](design.md#d02).

Two machines must never be the same agent at once. They would tangle its session, do the work
twice and cost twice as much. It can happen when:

- a machine only looks dead, because its network dropped, and comes back after another took over;
- several reports reach an idle manager at once, and several machines wake up for them;
- a follow-up task is taken by a second machine while the agent is still working.

**The lock is a lease: a lock that runs out.** To take it, a machine writes its name and a time 30
seconds ahead in the agent's row. It moves that time forward every 10 seconds while it works. If it
crashes, the lock runs out by itself. If the agent is busy, its task goes back on the queue and is
tried again a few seconds later, as today.

Three rules keep it safe:

- **Taking the lock is one step.** When two machines try at once, Postgres lets only one succeed.
- **Every save checks the lock in the same step.** `lock_number` goes up each time the lock is
  taken. A machine that comes back with an old number is refused, and stops. The machine's name is
  not enough, because copies started with `vd run --copies` share one.
- **Only the database's clock counts,** since the machines' clocks can differ.

**A machine that lost its lock stops.** It finds out the next time it renews, at most 10 seconds after
it is back. VD then ends the agent's run and deletes the folder, and pushes nothing more. Ending the
run takes a few seconds, so the agent itself could still push in those first 15 seconds or so: the
lock protects the records, not git. A machine that cannot reach the database cannot find out, and
goes on until it can.

Locks built into Postgres do not fit a 30-minute task. A
[row lock](https://www.postgresql.org/docs/current/explicit-locking.html) needs a transaction that
stays open all that time, and an advisory lock needs a database connection of its own for every busy
agent.

**The places of the agents at work are given out one at a time (R64).** Taking one is a short transaction that holds an
advisory lock for the whole project, counts the places whose agents' locks are held, and compares the files of their tasks.

## 5. Following up (R47)

Related decisions include [D45](design.md#d45), [D52](design.md#d52), [D59](design.md#d59).

The `conversation` column tells VD which request a message belongs to: the newest one with that
conversation.

- **Slack:** a new message starts a request, and a reply in its thread goes to that request. The conversation is
  `slack:<workspace>:<channel>:<thread>`, which also tells the adapter where to post the answers.
- **A goal of the backlog (R61):** the thread of the message that added it. When that was written inside another thread, or in the
  terminal, it goes as for a schedule.
- **A schedule or an event (R39, R63):** the conversation is `slack-channel:<channel>` until the first message about the request opens a
  thread there, and then that thread's. Without a Slack channel it is empty.
- **Terminal:** `vd ask` starts a request. `vd reply "Also add refunds"` goes to the latest request
  sent from that folder on that computer. `--to` names another request, or one agent.

**One rule for every agent: you can always write to it.** The same goes for agents that write to each other. A new
request, task or scope starts a new session, and a message to an agent's id goes on with an existing one.

| The agent | What happens to a message |
| --- | --- |
| Has work open | It is mail. A worker reads it while it works, a manager as its next turn |
| Has finished | It becomes the agent's next task. The agent goes on with its memory, in the repos it worked in, and the request is open again |

There is no time limit. Once the agent's work is on main, its branch starts again from the latest main.

**The result goes to whoever wrote the message.** The agent's manager also hears of it when it
changed main, or when its pull request is merged, so a question wakes nobody else. When nobody is at work any more,
the request is finished again.

**A message can come just as the agent finishes.** Both change the agent's row, so one goes first. Either way the message
becomes the next task, and none is lost.

## 6. What stays in NATS

Related decisions include [D04](design.md#d04).

Only messages. Two locks and the notes of the reviewer that used to be part of VD were there too, and went
with it on Dec 21.

## 7. Order of work

Each step is its own pull request, and VD works after each one.

1. **Records and locks:** `requests`, `agents` and `tasks`, with Postgres running locally.
2. **Runs:** `runs`, and `vd status` reads from the database. Managers can look up their workers
   with `check_agents`.
3. **Conversations with the person:** `messages`, and following up (R47).
4. **Sessions.** What section 6 lists stays in NATS.

## 8. Postgres on your own machine

Related decisions include [D58](design.md#d58).

`vd dev-server` starts Postgres next to NATS. It uses the Postgres installed on the machine, or else
the official Docker image. This Postgres has no password, answers only on that machine, and uses port
5442 so that it does not collide with one you already run.

On a cluster, also one on your own machine, Postgres has a password, which agents cannot read ([D79](design.md#d79)). The chart runs Postgres itself with
`postgres.enabled: true`, or uses yours. Its disk outlives the pod, so a restart loses nothing.

## 9. Not decided yet

- **Backups** of the Postgres that the chart runs. For work you cannot lose, use a managed one for now.
- **How long to keep things:** finished requests, sessions, attached files and the history (R44).
- **Work that waits for other work (R49).** It needs a way to say "start this after that", most
  likely one more column on `tasks`.
