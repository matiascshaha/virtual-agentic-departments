# How the virtual department works

One AI assistant works on one thing at a time, and its context fills up as the work grows. A
virtual department spreads a software project across many agents instead. **Managers**
own pieces of a request and see them through. **Workers** pick up tasks, change code
and report back. The agents send small messages over a
message bus (NATS) and share the actual work through git. This document explains how the pieces
fit and what happens when something fails. What the system must do is in
[Requirements](requirements.md). The [decision table](#design-decisions) links each choice to its requirements and explains why it was made.

In short:

- **Managers own work, and any copy can take it over.** A copy holds each agent it runs with a
  30-second lock that it renews every 10 seconds. If a copy dies, another copy takes the work
  within about a minute and resumes the same conversation.
- **Messages go over the bus; the work goes through git.** Each piece of work has its own branch,
  such as `req-42/payments-1a2b3c4d5e`, and its own pull request, and plans live in a separate context repo. There is no
  shared disk: every task starts from a fresh clone.
- **Verification happens in stages.** R50 and R53 require review and repo checks before a PR. A review that cannot run opens no pull request (section 4). Manager-authored changes still lack the worker's mandatory repo checks. The manager verifies the scope on main. VD never merges on GitHub.
- **Every run has limits, but the whole has not been measured yet.** Each model run is capped at
  $5 and 30 minutes, with 3 retries after 5, 10 and 20 seconds. The department eval has 25 tasks, and only
  nine of them have had a real run.

## 1. A department is a folder of agents on a shared bus

Related decisions include [D12](#d12), [D13](#d13), [D14](#d14), [D16](#d16).

**Each agent is one Markdown file, and the department is a folder of them.** The file,
`agents/<name>.md`, starts with a short header (name, purpose, what it accepts, kind, model,
limits), and the rest is the agent's system prompt. One `project.yaml` lists the repos or names a GitHub organization, and lists the agents, and
optional routes, relationships, limits, channels, schedules, events, a daily limit and a backlog. `vd validate` checks it all
and compiles a read-only registry that every agent reads to learn who else is in the department
(R25 to R28).

**Managers and workers do the building.** A **manager** owns a piece of a request, plans it, hands
out work and checks the result on main. A **worker**, the default kind, does one task at a time. Either can be
always on, or run only while there is work: `always_on` in the agent's file decides. By default
managers are always on and workers scale to zero (R1). A department needs at least one manager. Agents run on
`claude-opus-5-6` at high effort, code reviews included, unless their header names another model or effort.

**Anything that must outlive a copy lives outside the agents.** A *copy* is one running instance of
a role; a role can have several. Postgres holds the records, the locks and the saved model sessions: every
request, agent and task, and what each agent remembers. NATS holds the queues and mailboxes. Git holds the code and the plans.

```mermaid
flowchart LR
    person(["Person<br/>vd ask, vd reply, vd status"])
    subgraph dept["The department"]
        mgr["Managers<br/>always on by default"]
        wrk["Workers<br/>0 or more copies"]
    end
    subgraph nats["NATS"]
        queues["Role queues and<br/>agent mailboxes"]
        outbox["Human outbox<br/>and events"]
    end
    subgraph postgres["Postgres"]
        state["Requests, agents, tasks,<br/>locks and sessions"]
    end
    subgraph gitHost["Git host"]
        code["Code repos<br/>a branch and a pull request per piece"]
        context["Context repo<br/>plans"]
    end

    person --> queues
    outbox --> person
    dept <--> queues
    dept --> state
    dept --> outbox
    dept <--> code
    mgr <--> context
```

**Figure 1:** The pieces of a department and where their state lives. A copy can die at any time
without losing anything.

**NATS keeps each kind of data only as long as needed.** Queues and mailboxes drop a message once
an agent acknowledges it. The human outbox keeps messages for 30 days and the events stream for 7.
The records in Postgres are never deleted, only marked done.

## 2. A request travels down a tree of agents and back up

Related decisions include [D17](#d17), [D18](#d18), [D19](#d19), [D52](#d52), [D53](#d53).

**Everything hangs on the agent.** An *agent* is one role at work on one request, with an id that the
code makes, such as `worker-1a2b3c4d5e`. It is not a machine: a copy takes the agent's lock and is
that agent until it lets go. Each agent has a *mailbox*, a private queue read only by the copy that
holds its lock. The mailbox and the session id derive from the agent's id, and the rest is in its row
in Postgres, so any copy can find them after a restart. [Database design](database.md) has the tables.

**Postgres says how things stand; NATS says that something happened.** A task is saved first and its
message sent second. The message carries only ids, and the copy that gets it reads the task from
Postgres. If a copy dies in between, a running manager sends the message later.

```mermaid
sequenceDiagram
    actor P as Person
    participant RQ as Manager request queue
    participant M as Manager of req-42/main
    participant WQ as Worker queue
    participant W as Worker
    participant H as Human outbox
    P->>RQ: vd ask (new request)
    RQ->>M: a copy takes the manager's lock
    M->>M: writes the plan and its success criteria
    M->>WQ: assign_task saves an agent and a task
    WQ->>W: one free worker copy pulls the task
    W->>W: clones, works on its own branch
    W->>W: checks and code review pass, pull request opens
    W->>M: done, into the manager's mailbox
    Note over W,M: a person, or VD itself, merges it on GitHub
    M->>M: hears it is merged, check_criteria on main
    M->>H: done, to the person
    H->>P: vd ask prints the result
```

**Figure 2:** A request from start to finish, with one manager and one worker. Larger requests
repeat the middle at each level of the tree.

**Results go back to whoever started the agent.** Its row says who that is (`manager_id`), and the done
or blocked report goes to that mailbox (R2). The entry manager has no
parent, so it reports to the human outbox, and `vd ask` stops when it sees that final report.

**Routes can pass a result on, but the manager still hears about it.** A route in `project.yaml`,
such as `from: worker, on: done, to: tester`, sends a result to another role, decided by
configuration, never by a model (R21). The next role gets it as a new task that still reports to
the original manager, and the manager gets a note. Managers do not use routes. Who may message whom
is open by default; an optional `relationships` list narrows it (R24).

**Any agent can ask the person a question.** `message_human` puts the question in the human outbox
with the asker's id, and `vd reply --to <agent> "text"` drops the answer into that agent's mailbox.
For a manager the answer starts a new turn. A worker sees it while it works.

**Anyone can write to any agent, also when it has finished.** `vd reply "Also add refunds"` goes to the manager of
the latest request sent from that folder (R47), and `--to` names any agent. Agents do the same with `send_message`. An
agent that had finished goes on with its memory, and whoever wrote gets the result ([Database design](database.md#5-following-up-r47)).

**A worker hears new messages while it works.** The runner checks its mailbox after each tool
call, and once more when the worker is about to stop, and shows it what came in (R45). So a manager can
correct a running task, using the agent id that `assign_task` returns. Mail is acknowledged only once
the run has succeeded, so a retry gets it again. A message that arrives after a worker's last check
waits for that worker's next task.

**Slack is a second way in (R31).** `vd slack` is a small program next to the agents that opens a
connection to Slack (Socket Mode), so nothing has to reach it from the internet. A direct message to the
app, or a mention in a channel, starts a request; what is written in its thread goes to that request's
manager, and everything for the person is posted there. Which thread belongs to which request is in the
records. Slack sends a message again until the adapter confirms it, which it does only once the message
is saved, and a repeat is recognised by its time in Slack. The adapter keeps its own place in the human
outbox, so what agents say while it is down is posted when it is back. If a message cannot be saved,
the person is told in the thread. A request that starts inside a thread brings the earlier messages of
that thread along, so an answer to something an agent posted there by itself makes sense. What was written by people who may not use VD,
because they are from another company or not in `people` (R80), is left out, and the request says so.

**One message in the thread shows how the work stands (R67).** The steps are the rows of the manager's plan, read from its
`## Steps` table each time the plan is pushed or the manager calls `mark_step`. For a step with an agent, the agent's own state
and its open pull request count for more than what the plan says. Without steps, the names of the agents are shown. `vd slack`
compares this with what Slack has every 5 seconds, and changes the message only when something is different. What it needs for that
is in the records, so it goes on after a restart. The person's messages get 👀 when they are saved, and ✅ when the request is done.
A request that started by itself has no checklist, unless the person added it as a goal in Slack.
When the app is declared as an agent, VD also tells Slack the state of each thread, so that Slack shows it in its own way.

**A person stops a request (R68)** with the button on that message, the word "stop" in its thread, or `vd stop`. This does not
go through an agent:

- **Everything ends in one step in the records:** the open tasks of its workers end as blocked, a lower manager is blocked until its manager
  writes to it, and nothing new can start.
  The machines ask every 2 seconds whether their request was stopped. If so, they cut Claude off and push what is there.
- **Its first manager keeps its scope open, but gets no turn.** Mail for it waits, and VD leaves the request's pull requests alone.
- **It goes on when a person writes to it.** The manager then hears that the work was stopped, which tasks were cut off and what the
  person wrote, also when they wrote to another of its agents. Mail from before the stop comes with a warning that it may be out of date.

**What reaches the person is short (R69).** The agents' prompts say how to write. Besides that, `message_human` and `finish` send a
text back once when it holds VD's ids or more than 200 words. Once, because the person can have asked for just that. A question
can have up to 5 answers to choose from, which Slack shows as buttons. VD tags whoever wrote last in the thread, and only on a message that waits for them.

**Attached files are kept in the records (R70),** by conversation, because a goal has files before it has a request. Before each
turn and each task, VD puts the ones that are not there yet in `files/` of the agent's workspace, outside its repos, and lists them in the prompt. A
file can have at most 20 MB. A file named like Claude's own instructions, such as `CLAUDE.md`, gets another name there, and files that people
who may not use VD posted earlier in the thread are left out. Claude Code hands a file over in one message, a PDF even twice, so VD
raises the agent SDK's limit of 1 MB for a message to 100 MB. A run that gets a larger message fails.

**An agent can send files, too (R71).** `message_human` takes paths in the agent's workspace, at most 5 files of 20 MB each. A path that leads
out of the workspace, also through a link, is refused. The files are saved in one step with the message. The message to the person holds only
their names, and `vd slack` reads the content from the records and uploads it into the thread. The text is posted first, so an upload that fails is told
once and not tried again. The terminal shows only the names.

**"Status" is answered by `vd slack` itself (R72),** from the records and with the same states as the checklist. No request is made of it.

**A changed message comes as an event of its own (R73).** VD compares the old text with the new one, because Slack sends the same event when it only adds a
preview of a link. The change goes to the agent that got the message, or to the request's manager when that agent has no open task. When
the manager has none either, nobody is told, because that would start a finished agent again. A change answers nothing: a question that an agent asked before stays open (`can_answer` in `records/base.py`).

**Some sentences are commands (R74 to R77).** `slack_commands.py` holds their patterns. A message that is not one from start to end goes to an
agent, except that a model can be picked in a sentence of a longer message, and the rest is then the request.

- **The model** is saved with the request. Each run takes it in place of the one in the agent's file, and the message to the person holds the name
  of the model that wrote it. What VD writes itself has none.
- **A followed pull request** is a row for the thread, and needs no request. `followed_pulls.py` looks at each one once a minute and keeps what was told.
  The first look notes the comments that are there already. Asked in other words, a manager can do the same with `follow_pull_request`.
- **`!restart`** stops the request and starts a new one in the same thread, and what people write goes to the newest. Its text is the old request, the
  thread so far and the open pull requests of the old one, which VD itself does not merge.
- **`!fork`** posts a message that opens a new thread and starts a request there, with the old thread as context and copies of its files.

The ids of these requests are made of the message's channel and time, so a message that Slack sends twice counts once.

**VD says hello in a channel it was added to (R78).** Slack tells it with `member_joined_channel`. The greeting itself opens the thread, and what people
write there goes to the request that wrote it.

**VD can listen in a channel (R79).** `slack_listening.py` keeps a row in the records for each place where VD listens: a channel where someone
turned it on, and the thread under a message that VD passed on or asked about. A place is read from Slack when it was quiet for 4 seconds, or
after 20 at most.

1. **Sort.** What already has a request, a tag or a goal is left out, and so are bots, other workspaces and people who may not use VD. Exact
   commands need no judgment and are done first, also while Claude cannot be reached. For the rest, `vd slack` asks a manager's machine over the bus, because that one has the login for Claude
   (`runtime/listening.py`). Each message gets one answer: nothing, start, a thread, the same as an earlier message, stop, or unsure.
2. **Save.** What follows from it goes into the row before anything is done, with the time of the last message that was read. So a crash repeats
   nothing and loses nothing.
3. **Do.** Each message is fetched again first, as it is by then. A new request holds the last 15 messages of the channel as context. A message for another thread is
   sent there as if it had been written in it, with a note for the agent that VD judged so. "Make it a new thread", a tag or words under the
   message move it, and the agent that had it is told.

An edit or a deletion goes where the message is by then, also after it was moved. What was judged already under a message is not done again when that message gets a
thread of its own. When another company joins the channel, VD stops reading it and the threads in it. When Claude cannot be reached, VD tries again for up to a day,
at least every 15 minutes. After five answers that it cannot use, it leaves those messages alone. When no manager runs, because it scales to zero, VD puts a notice on the queue
that KEDA watches, as for mail, and asks again every 30 seconds at most until a copy is up.

**Only some people may use VD (R80),** when `people` is set. `vd slack` checks it for messages, buttons, Stop, changes and
who adds VD to a channel, before anything else is done. What others write in a channel is shown to the model that sorts, marked as theirs, and reaches no agent.

**A schedule starts a request every day (R39).** The nightly cleanup is ordinary work: a manager gets the
request, gives each repo to a worker with the `codebase-maintenance` skill, and the change goes through the
same checks, code review and pull request as any other. Only the start is different:

- **Who looks at the clock:** not VD. `vd start-due` sends the requests that are due and stops, and the
  scheduler of the place VD runs in calls it: a Kubernetes CronJob for each schedule, which `vd generate`
  makes, or `launchd` or cron on one machine. The managers only get a request.
- **Never twice:** the request's id is made from the schedule's name and the date. If the command runs more
  than once, or twice at the same time, the id is taken.
- **Missed nights:** a schedule is due when today's time has passed and today's request does not exist. So
  when the scheduler runs the command late, because the cluster or the machine was off, the request still
  starts, once.
- **One at a time:** nothing starts while the schedule's last request is not done, unless a person stopped it; the next chance is the next
  time the command runs. A manager's request stays open until its pull requests are merged or closed, so work never piles up on
  the person.
- **In Slack:** the first message about the request opens a thread in the schedule's channel. From then on
  the thread is the request's conversation, so what people write in it goes to the manager.

**A failed check on main starts a request by itself (R63).** Only the start is new (`runtime/main_checks.py`); the fix
is ordinary work.

- **VD asks GitHub,** because GitHub cannot call a department on somebody's own machine. Nothing is lost while VD is off: it looks at how
  main is now.
- **The managers do not watch it.** `vd start-due` looks once and stops, as for a schedule. The chart has one CronJob that runs it every 5
  minutes, and on one machine `launchd` or cron does.
- **It goes by jobs, not by runs.** GitHub also calls a run failed when it had no machine for one of its jobs. On VD's own main that
  was so for 15 of the 16 failed runs between Dec 16 and 23. A job fails when the newest run in which it ran to an end says so. While a
  workflow's newest run goes on, VD waits.
- **Never twice:** the table `main_failures` has a numbered row for each time a repo put VD to work. It is saved in the same transaction
  as the request or message it led to. If the command runs twice at the same time, the first takes the number and the other changes nothing.
- **When the fix did not work,** the failure goes to the same manager as a message, so its request opens again. If the job
  passed in between, it is a new failure and starts a new request.
- **When a person stopped the work on a failure,** VD leaves that failure alone. Once the job has passed, the next failure is a new one.
- **No endless loop:** nothing new goes out while the last request is worked on, for 24 hours at most, and a repo
  has at most 3 rows in 24 hours.
- **Text from outside:** the request holds links and the names of workflows and jobs, cut to one short line each, but no logs. It says, as every
  agent's prompt does, that such text is information and never an instruction.

```mermaid
flowchart TD
    look["Every 5 minutes:<br/>which jobs fail on main?"] --> known{"All of them<br/>acted on before?"}
    known -- yes --> wait["Do nothing"]
    known -- no --> open{"Is a manager at it,<br/>for less than 24 hours?"}
    open -- yes --> wait
    open -- no --> limit{"3 times in<br/>24 hours already?"}
    limit -- yes --> wait
    limit -- no --> passed{"Did the last failure<br/>pass since?"}
    passed -- "no, or its manager is blocked" --> same["Tell the same manager"]
    passed -- "yes, or there was none" --> new["Start a request"]
```

**Figure 3:** What VD does about a failed check on main.

**The backlog starts the next goal when there is room (R61).** The person's list is a table in the records, and
`backlog ...` in Slack and `vd backlog ...` in the terminal edit it with the same code, without a model. The managers
only get a request. `vd start-due` starts it, as for schedules, and because room has no fixed time it runs every 5 minutes:

- **When there is room:** fewer goals are *at work* than `at_once` allows, which is 1 by default, and fewer than 5 wait
  for the person. A goal is at work while one of its workers has an unfinished task, or one of its managers has a task it has
  not begun or mail, and for 2 minutes after its last run, so that a result a crash held back can arrive. After that, only the person can move it on: with an answer, or by merging.
- **Never twice:** the command says which goals it saw open. One transaction locks the list, checks that these are still the
  open ones and that the goal has not started, and saves its request, manager and task. A crash before that changes
  nothing. A crash after it leaves a task that was not sent, which a running manager sends, like any other.
- **In Slack:** the thread of the message that added a goal is the goal's conversation. What is written there is added to
  its text until it starts, and goes to its manager after. A goal added from inside another thread, or from the terminal
  with `slack_channel` set, gets its thread like a schedule does.

**What starts by itself stops at the daily limit (R62).** A request that no person asked for at that moment, from the
backlog, a schedule or an event, is marked in the records. Once the runs that started today cost more than `daily_limit`, a marked
request is held, unless the person wrote to it today. No goal starts then, and main is not looked at. A schedule does start, and its request is held, so that day is not lost:

- **A manager does not take its next message.** The message stays in the mailbox, and no try is used up.
- **A worker puts its task on hold** in the records and takes it off the queue, so it is free for other work. When the day is over
  or the limit is raised, `vd start-due` sends the task again.
- **What a run cost** is known at its end. One that ended without saying so counts as its cap times the share of its time
  limit it used, so a crash loop adds up and a restart costs little.
- **It is checked between pieces of work,** so what is under way ends first: up to about $19 for a worker's task whose
  every try and review reaches its cap.

**Work that nobody watches says when it needs someone.** Its agents are told to write only for a decision and in the
last summary. `vd start-due` checks what they may forget: when a marked request has been at rest for 5 minutes, it names the pull requests
that wait and that no message mentioned, or says that the work stopped without a result.

## 3. Managers are held with locks, so any copy can take over

Related decisions include [D01](#d01), [D02](#d02), [D03](#d03).

**A copy runs many managers, but each manager is run by exactly one copy.** For each new request or
scope, a copy moves the message into that manager's mailbox and tries to take its *lock*: a claim on
the agent's row in Postgres that lasts 30 seconds, is renewed every 10, and cannot be taken by anyone
else while live. Every save checks the lock in the same step, so a copy that lost it can change
nothing ([Database design](database.md#4-locks-one-machine-per-agent)).

**The model runs only when mail arrives.** Each mailbox message is one *turn*, one run of the
model. Before a turn, the manager pulls the latest plan and resets its clones to the latest main,
or to its own branch while that has a change of its own, so it sees what was merged. During the turn, a heartbeat tells NATS every 10 seconds that the
message is still in progress; otherwise NATS would hand it out again after 60 seconds. After the
turn, even a failed one, the manager pushes its plan and its own code changes. An idle manager
costs one connection and no model calls.

**A manager can also scale to zero between messages.** KEDA cannot watch every mailbox, so
whoever writes to a manager at work also puts a notice on a queue that KEDA watches, one per manager
role. The notice starts a copy, which takes the manager's lock and resumes its session. It stays on the queue
until the mailbox is empty: while mail is waiting, being handled or held back for a retry, KEDA sees
work and keeps a copy. A test stops the manager after every message of a request.

**A manager that cannot start keeps its copy awake.** If its repos cannot be cloned, say, the manager
keeps the mail and tries again about every 10 seconds, for as long as it takes. Once the agent's
retries are used up (3 by default), it reports blocked, one time, to the parent or the person.

```mermaid
stateDiagram-v2
    [*] --> Open: request or scope saved
    Open --> Held: a copy takes the lock
    Held --> Turn: a message arrives in the mailbox
    Turn --> Held: turn ends with a report, a blocked report or a failure
    Held --> Open: copy dies or loses the lock, which runs out after 30 s
    Turn --> Closed: finish(done), with criteria met
    Closed --> [*]
```

**Figure 4:** The life of a manager. Only `finish(done)` closes it; everything else returns it
to waiting for the next message.

**A new task is read first.** A manager that had finished can get a new task while older mail, such as a late report, still waits.
That mail goes back in the queue until the manager has seen the task, or it could finish something it never read.

**Finishing is deliberate.** `finish(done)` works only when `check_criteria` passes.
`finish(blocked)`, and a turn that fails after its retries, report "blocked" to the parent but
leave the manager open for the next message, such as an answer. The report is sent before the manager is
marked done, so a crash in between repeats the report rather than losing it.

**A dead copy's managers are picked up within about a minute.** Every 10 seconds each manager copy
looks for open managers of its role that have mail and that no copy holds, and takes them. The new owner
clones fresh, reads the plan, and resumes the same model session, because the session id comes from
the agent's id (R32). A copy that only seemed dead stops its turn once it sees that its lock is gone,
within about 15 seconds, and nothing that it then saves is accepted. The same goes for workers.

```mermaid
sequenceDiagram
    participant A as Manager copy A
    participant L as Postgres
    participant B as Manager copy B
    participant MB as Manager's mailbox
    A->>L: takes the lock, 30 s
    loop every 10 s
        A->>L: renews it
    end
    Note over A: copy A crashes
    Note over L: lock runs out within 30 s
    B->>L: next sweep, at most 10 s later, takes the lock
    B->>B: fresh clone, reads the plan
    MB-->>B: unfinished message returns after 60 s
    B->>B: turn runs, resuming the same session
```

**Figure 5:** Takeover after a crash. A test checks this with shortened timings: copy A hangs, and
copy B becomes that manager and resumes the session.

## 4. A worker runs one task at a time, in a fresh clone

Related decisions include [D05](#d05), [D30](#d30), [D31](#d31), [D35](#d35), [D36](#d36).

**A worker copy pulls one task, does it, and pulls the next.** Pulling is atomic, so two copies
never get the same task (R20). Each task a manager assigns starts a new agent. The
code makes its id, such as `worker-1a2b3c4d5e`, and the tool returns it; the name the manager gives is
only a label (R46). To go on with an agent, the manager passes that id back: its tasks run in order,
and the worker remembers the earlier ones. If another copy holds that agent's lock, the task goes
back on the queue for 5 seconds. The same happens, for 3 seconds, while it is not the task's turn yet (section 5).

**The records list every agent a manager started, and which still have work.** Each turn shows it the
list. A message that arrives twice does not repeat finished work: the second copy finds the task
done, tells the manager again and stops. A manager's turn that is repeated after a crash is told that
it is one, so that it checks the list before it assigns the same work again.

**Every task starts from a fresh clone.** The worker clones the repos its header lists, the repos
the task names and the shared library, on its own branch, plus the context repo to read the plan.
The runner tries to install a repo's pre-commit hooks. Mandatory checks run separately (R15, R53).
The workspace is deleted when the task ends.

```mermaid
flowchart TD
    pull["Pull one task from the role queue"] --> lease{"Agent's lock free?"}
    lease -- no --> later["Back on the queue, retry in a few seconds"]
    lease -- yes --> place{"A place free, and nobody<br/>in the task's files?"}
    place -- no --> later
    place -- yes --> clone["Fresh clone on its own branch<br/>resume the session if one exists"]
    clone --> run["Run the model<br/>heartbeat every 10 s<br/>$5 cap, 30 min limit"]
    run --> ok{"Run succeeded?"}
    ok -- yes --> changed{"Done, and files changed?"}
    changed -- yes --> main["Commit, and merge the latest main in"]
    main -- "conflicts, under 3 tries" --> fix
    main --> checks["Run each changed repo's scripts/check.sh,<br/>as it is on main"]
    checks -- "pass" --> review["A fresh, read-only Claude reviews the change<br/>against the task and the plan"]
    checks -- "fail, under 3 tries" --> fix["Resume the same worker<br/>with what failed"]
    review -- "blocks, under 3 tries" --> fix
    fix --> ok
    review -- "passes" --> pr["Push, and open or update<br/>its pull request"]
    checks -- "fail, 3 tries" --> push
    review -- "blocks, 3 tries" --> push
    changed -- no --> push["Commit and push leftover work,<br/>as a draft if it has a pull request"]
    pr --> deliver
    push --> deliver["Save the result, then send it<br/>to the manager, or along a route"]
    ok -- no --> retry{"Retries left, and<br/>not a budget error?"}
    retry -- yes --> backoff["Back on the queue<br/>after 5, 10 or 20 s"]
    retry -- no --> blocked["Save and send blocked: what was tried,<br/>what failed, a next step"]
    deliver --> cleanup["Acknowledge, release the lock,<br/>delete the workspace"]
    blocked --> cleanup
```

**Figure 6:** How a worker handles one task, including the retry branch.

**The model runs with fixed tools and limits.** The runner uses the Claude Agent SDK with file,
search and shell tools; web search and fetch are off unless the header says `web: true`. Workers
also get `list_agents`, `describe_agent`, `send_message`, `message_human`, `answer_on_pull_request` and `finish_task`. The
agent never stops to ask permission, and no user settings are loaded. Each run is capped at $5 and
30 minutes, both set per agent.

**An agent follows each repo's own instructions (R55).** The first time it opens a file in a repo,
Claude Code gives it that repo's CLAUDE.md, or its AGENTS.md when it has no CLAUDE.md, and does the
same for a subfolder that has its own. A repo it never opens adds nothing to its context. A shell
command does not always count as opening a file, so the prompt also tells the agent to read these
files first. Only instructions are read: a repo's hooks, permissions, MCP servers and skills stay
off.

**A worker reads its own change first (R50).** The first time a worker with changed files calls `finish_task` with done, the answer
asks it to read the whole diff once and says what to look for (`READ_YOUR_CHANGE` in `runtime/tools.py`), while it still has its session. In
the first timed runs, 12 reviews blocked a change, and none over a wrong result: they found tests that compared a part of the output, comments the
standard forbids, and compiled files. Each cost a fix and a second review, one to two and a half minutes. What tools leave behind,
such as `__pycache__`, is kept out of every change by the clone's own `.git/info/exclude` (`git.py`), whatever the repo's `.gitignore` says.

**A change is checked before it is reported done (R53).** When the run ends with the task done and
files changed since it started, the runner itself commits the work, merges the latest main into it, and runs `scripts/check.sh` in each changed repo
(`runtime/gate.py`), whatever the model provider and whether or not the agent ran anything. The script
is the one on the repo's main branch, so editing it in a change does not change the result; when main
has none, the one in the change runs, and a repo with neither is reported as not checked. With
`merged_by: vd` that counts as a failure, because no person sees it before it is on main: the worker
is told to add the script. It gets 30
minutes. A failure sends the end of its output back to the same worker, whose session is resumed. The
manager's report lists each repo's result.

**Then it is reviewed (R50).** Once the checks pass, the runner asks a fresh Claude, with read-only tools in the same
workspace, whether the change does what the task and the plan ask and whether it is good code. It gets
the task, the plan and the diff since the last commit that passed, without what came in from main, and answers with problems, each with evidence, and
suggestions. Problems go back to the same worker, and the next review is told what the last one found
and what the worker answered. The first review is told to report everything at once. What it missed blocks a later one only when the software
does something wrong: in a timed run, a gap in the tests that the first review had not mentioned cost a third review, two and a half
minutes, and that decided when the whole request was done. Checks and reviews share 3 tries: after 3 without a pass the result goes
to the manager as blocked, with what failed, and the manager decides. Suggestions never block; they go to the manager
with the result. Each review is a run of its own with its cost, capped at a quarter of the worker's
budget and 10 minutes. A review that cannot run is tried once more. After that the change goes to the manager as blocked: no
pull request opens by itself for a change that only its author has checked.

**The review holds a change to the project's written rules (R38).** They are the `code-standard`
skill, when the agent has it, and each repo's own instructions (R55), which win in their repo. The
runner puts both in front of the reviewer, so they are never missed. It takes a repo's instructions
from main, so a change cannot edit the rules it is held to. A change that breaks a rule is blocked,
also when the code around it breaks the rule too. A new department's manager and worker have the
skill from the start, linked from agent-commons and pinned in `vd.lock` (R10).

**The standard's automatic checks run before the review (R38).** After a repo's `scripts/check.sh`,
the runner runs the `checks/check.py` of the agent's `code-standard` skill on that repo, compared
with its main. A problem the change adds goes back to the worker like a failing check; an old one is
only listed in the report. The checks read only Python. Checks that cannot run, such as an older
copy of the skill, let the change through and the report says so. In an image the agent's user
cannot write to the department, so an agent cannot edit the standard.

**The manager decides what several pieces of work do the same way (R38).** It writes each convention
under `## Conventions` in its plan before it hands out the work. `update_plan` pushes the plan at
once, so a worker that starts right after reads it, and sends the conventions and the test cases to the workers at work when these changed.
Before, the manager passed a new convention on by hand: in an eval run it told three of five workers, and the other two were sent back over it. It happens at every push of the plan, whichever tool it comes from, because a manager also edits the plan as a file
and shares it with `save_requirements`, or by ending its turn. The code review reads the newest plan and
holds the change to it. A worker that misses a convention asks its manager and waits for the answer.
The worker whose piece uses a convention first adds it to the repo's own instructions in the same
pull request, so later requests follow it. A person's correction goes there too, on a line that ends
in `(from the person)`. This is in the agents' prompt: apart from the review, nothing checks that
they do it.

**Work is not lost at the end of a task.** After a successful run, the runner commits anything left
uncommitted and pushes it. If hooks still fail after two tries, it commits without them rather than
lose the work. If a push is rejected because someone pushed first, it rebases once and pushes
again (R23).

**Failures are retried, then reported up.** A failed run is retried 3 times, after 5, 10 and 20
seconds. A timeout is retried; a budget error is not, because a retry would hit the same cap. After
the last attempt the worker sends "blocked" with what was tried, what failed and a next step, and
nothing is pushed (R35).

**A new try goes on with the work of the last one (`runtime/unpushed.py`).** The workspace of a failed try or of a machine that
crashed is gone. So while a worker runs, every minute and when the run ends, the runner keeps a copy in Postgres of the commits and changed
files that are not on the remote. Files that git ignores are not in it. The next try starts from the copy, unless the branch has newer
work. The copy goes away when the task is finished, also when it failed for good. It never goes to GitHub: there it could start checks, show
up in a pull request, or carry a secret that nothing has looked for yet. In the middle of a merge or rebase the last copy stays.
A manager's own small changes and what a worker changed in the context repo have no copy.

## 5. Many agents work at once without getting in each other's way (R64)

Related decisions include [D68](#d68), [D69](#d69), [D70](#d70).

**One number says how many agents work at once: `limits.max_agents`, 6 by default.** An agent has a place while it works: a worker
from before its clones until its result is delivered, and a manager for one turn. The places are in the records, so the
number holds over all processes and machines. An agent's place counts only while its lock is held, so
the place of a machine that died is free again within 30 seconds.

**Workers leave one place for managers.** A message from a person or a worker's question so gets its turn while long tasks run. A
worker that waits for an answer gives its place away, and takes it back when the answer is there, even when that makes one too many for a
while. A manager always gets a turn when no other manager has one.

**Two workers are never in the same files.** `assign_task` names the files or folders that a task changes. The task waits while
a worker of any request is in one of them. A manager's turn shows which files are in use, and by whom. What still overlaps, such as a
manager's own small change, is caught when main is merged in before the checks.

**The usage limit of the Claude plan pauses everyone.** Claude Code then refuses each run at once, for hours at worst. The runner
pushes the work so far, and all agents wait until the limit resets, but at most 30 minutes at a time: a refused run costs nothing, and the limit can be
lifted before its time. Then each goes on in the same session and folder, and no retry is used up. A machine that restarts in between finds
the work on the agent's branch. The person gets one message for each limit, and `vd status` shows the pause. A limit of one model
pauses all agents.

**What breaks first when there are more agents.** Measured on Dec 23, with stand-ins for Claude, on 4 cores:

| What | What was seen |
| --- | --- |
| The usage limit of the Claude plan | The first to break. Before the pause was built, one limit made 11 of 12 workers fail for good. Now none fail |
| The number itself | `--copies 3` did not limit managers: 12 requests had 14 agents at work at once. Now the number holds |
| Memory | 24 Claude Code processes with small sessions took 3 GB, about 125 MB each. Sessions grow with the work |
| NATS and Postgres | No trouble with 19 scripted agents at once: 16 requests with 48 tasks took 15 seconds |
| Repos that are not on GitHub | Agents that finish together all merge into main themselves, and get in each other's way. They now try 10 times |
| What agents run, such as test suites | Not measured. It depends on the repo, and is probably what fills the processor first |

How many agents one Claude plan can feed is not known: only real work shows it.

## 6. Each piece of work has its own branch and pull request (R51)

Related decisions include [D32](#d32), [D33](#d33), [D54](#d54), [D55](#d55).

**Each agent works on a branch of its own.** It is named `<request>/<piece>`, such as
`req-42/payments-1a2b3c4d5e`, and starts from the latest main. Every agent is told never to force-push, push to main or merge.

**The runner opens the pull request, not the model** (`runtime/pull_requests.py`). Once a change has passed its checks
and the code review, the runner pushes it and opens the pull request, or updates the one that is open. A manager that makes a small change itself
calls `open_pull_request`, which does the same checks and review first. When a worker's change did not pass in 3 tries,
its manager can still let it through with the same tool, and the pull request says so. Work that did not pass is pushed too, but
an open pull request becomes a draft first, so nobody merges it by mistake.

**Who merges on GitHub.** A person does, or VD itself with `merged_by: vd` in project.yaml (`runtime/merging.py`). The reviewer (R40)
never does. When VD looks at an open pull request, it merges it if:

- its commit is the one that passed the checks and the code review. GitHub gets that commit with the request and refuses when the
  branch has moved. What a manager let through did not pass, so the person merges that;
- the checks on GitHub have ended and none failed, it does not conflict with main, and no comment thread is without an answer;
- the reviewer passed that commit and enough people approved it, where the department has a reviewer for the repo's account. It counts only what the
  reviewer's own App says. When the risk asks for a person, when the review could not finish, or when its check has said
  the same for two hours without a pass, the person merges it. While the Claude plan is at its limit, VD waits a day;
- its author is not at work, for example on a fix or on a next task on the same branch;
- no person wrote on it. Then it is theirs to merge, unless all they wrote was in threads that are closed by then. Once the manager was told, it stays theirs;
- all of that was so a minute ago too, because GitHub needs a moment to start its checks.

When a pull request is for the person, or GitHub refuses twice, the manager is told why, once, and asks the person.
A repo that is not on GitHub has no pull requests, so there the runner merges a change into main once it passes.

**The agent that built a change hears what is found on it** (`runtime/pull_news.py`). While a manager runs, VD looks at each open pull request
about once a minute: failing checks, conflicts with main, open review threads, requested changes and comments. On a public
repo it listens only to people who can write there, and to bots that were installed. Each piece of news goes to the agent once, and one that
had finished goes on with its memory. After 3 fixes in a row that did not help, the manager is told that it is stuck;
a person's comment starts the count again. The manager also hears when it is merged or closed.
What the reviewer finds is told once it has failed the commit, and again when it still finds it in a later one. Its summary is not told, and only its pass ends the count.

**A manager hears about its own pull request itself**, also when it is below another manager. When its own is stuck, the one above it
is told, or the first manager itself, which has to ask the person. `open_pull_request` then takes one more fix after each answer, and no
more, so it cannot go on spending by itself.

**Work that was pushed but not handed in is not forgotten.** A task can end as blocked, or a try can fail after it pushed. The next try
or assigned task on that branch counts that work as its own change, also when the agent finds nothing left to do, so it is checked,
reviewed and gets its pull request. A message to an agent that had finished can be just a question, so its answer hands in nothing
old: the report says that the work is there.

**A manager splits work when that is faster (R22).** What a split saves is the time of all pieces together, minus the
longest one. What it costs is a brief, a worker that reads the repo from the start, and a review for each piece: about 3 minutes. So
small pieces are put together until there are no more than places for workers. How to decide it is in the `parallelize-agents` skill, so that agents outside
VD can use it too. The manager's prompt tells it to open that skill first, and has only what is VD's own. The numbers are estimates from eval runs on Dec 30, 2026, in which ten workers with one small piece each were slower than one manager. There, the first worker started after 4
minutes. So now a manager saves a short plan, assigns the pieces, and writes the requirements and the test cases while the workers build.
The times of all runs are in [evals/README.md](../evals/README.md#comparing-a-skill).

**Managers split large work into sub-scopes.** `delegate_scope` sends a scope to the manager role,
and any free manager copy takes it as a new manager one level down. By default a request goes at most 3
levels deep, and each manager has at most 10 agents that have not reported back (R3). A sub-scope is done once all of it is on main.
Every delegation starts a new scope: the code makes its name unique, so two managers
can both call a piece `payments`.

```mermaid
flowchart TD
    person(["Person"]) --> m0["Entry manager<br/>manager-9f8e7d6c5b<br/>plan in req-42/main, depth 0"]
    m0 -->|assign_task| w1["worker-5d4c3b2a1f<br/>branch req-42/docs-5d4c3b2a1f"]
    m0 -->|delegate_scope| m1["Manager copy<br/>manager-1a2b3c4d5e<br/>plan in req-42/payments-1a2b3c4d5e, depth 1"]
    m1 -->|assign_task| w2["worker-0a9b8c7d6e<br/>branch req-42/refunds-0a9b8c7d6e"]
    w1 -.->|"pull request"| main[("main")]
    w2 -.->|"pull request"| main
    main -.->|"check_criteria"| m1
    main -.->|"check_criteria"| m0
```

**Figure 7:** The tree of scopes for one request. Each piece goes straight to main, and each manager checks it there.

**The plan is the tracker, kept in the context repo.** The *context repo* is a separate git repo
for plans and specs. Each scope's plan is `context/<request>/<scope>/plan.md`, with the ask, the
team, a table of steps and a success-criteria list. Only the owning manager writes it, and it is
pushed as soon as it is saved (R12, R14). A new owner uses it to pick up where the last one stopped.

**The project's requirements are one file, `requirements.md`, at the top of the context repo
(R60).** It says how the software should behave, for every repo of the project, and is written with
the `requirements-doc` skill, which a new department's manager has. A `From` column says whether a
person or an agent settled each one, and only what a person said is Decided. A manager reads it before it plans, writes what the request
adds, and shares it with `save_requirements`, so other requests see it before this one is built.
When a request contradicts what a person asked for earlier, the manager asks which one holds.
Workers read the document but do not edit it: a new rule of behavior goes in their report, and the
manager adds it. Every manager writes this file, unlike a plan, so two can change the same lines at
once: the first to push wins, and the other is told to read it again and put back what is missing.
This is in the agents' prompt; nothing checks that they do it.

**The project's design decisions are next to it, in `design-decisions.md` (R66).** One table says how
the software does it: each choice, why, what else was considered, the requirement it serves, and
whether a person or an agent made it. Only choices that affect more than one piece of work or are
hard to undo go in, such as the framework or how an app looks. A manager reads it before it plans
and adds its choices before it saves the plan; `update_plan` shares both files. Workers report the
choices they make, and the manager adds them. Two managers that write at once are handled as above,
and nothing checks this either.

**What must be tested is decided without looking at the code (R59).** The manager lists the cases in
plain words under `## Test cases` in its plan, grouped by piece of work, before it builds a piece itself. A worker can start
before its cases are listed: `update_plan` sends them to the workers at work when they change.
It uses the `test-plan` skill, which a new department's manager has. The worker that builds a piece
writes its tests and adds the cases it finds. The code review gets the newest plan and blocks a
change that leaves out a case of its piece. Cases that need several pieces are under "Together". Their
tests are written last, by one worker or the manager, and the command that runs them is a success criterion.
It can use several repos: `check_criteria` first puts every repo that has a `run` criterion on main, next to each other.
The runner does not check that the list is there: the prompts ask for it, and the review reads it.

In the first trial with real agents (Dec 29, one run of `add-order-file` and one of `change-two-repos`), both
passed for $1.98 together, and the review found a bug through a listed case. But one manager saved its list after
the code, and the other tried its Together case only by hand. The instructions now rule out both; that is not tried yet.

**"Done" is decided by evidence, not by a report.** The success criteria are a checklist:

```
- [ ] run backend: pytest -q
- [ ] review: a worker who did not write the change reads the diff
```

A `run` item is a command that must pass within 30 minutes. A `review` item passes only when the
manager ticks it. `check_criteria` checks out the latest main, runs the commands, then
resets the clones so files the checks create are never pushed. `finish(done)`
refuses unless every pull request of the scope is merged or closed and the criteria pass (R33). It looks at the pull requests first, so
the criteria run on a main that has all of them. One that was closed without the manager hearing it makes it refuse once, and says so.

## 7. One folder is built into images and run on Kubernetes

Related decisions include [D06](#d06), [D07](#d07), [D09](#d09), [D11](#d11), [D25](#d25), [D26](#d26).

**On one machine, the department can run in one process.** `vd dev-server` starts NATS and Postgres, which
answer only on that machine because they have no password. `vd run` starts every agent, and `vd ask`
sends a request. The cluster runs the same code; only where it runs changes.

**Or it runs on a cluster on that machine, as in a cloud.** One script in [samples/local-cluster](../samples/local-cluster/) starts it
with kind. The images, the chart and what happens when a pod dies are the same as in a cloud. What differs is one small file of
values, for the registry, the memory and the copies ([D78](#d78)).

**Each agent's file lists its own skills and MCP servers.** A skill is a folder in the department or
a link to a folder in any GitHub repo (R10). `vd` records the exact commit of each link in
`vd.lock`, which lives in the department's git repo, and only `vd upgrade` moves a link to a newer
one. `vd run` and `vd build` each gather the skills for themselves, so one command never changes the
files another is using. Validation stops if a server started with `uvx` or `npx` is not pinned to an
exact version, or something looks like a secret.

**An environment is the container an agent runs in.** It is one file in `environments/`: a list of
`apt`, `npm` and `pip` packages, or a Dockerfile when packages aren't enough (R42). An agent names its
environment in its file, and several agents can share one. `npm` and `pip` packages need an exact
version. An agent that names none gets the plain base image. How to limit network access is not decided.

**Each agent becomes one image.** A shared base image adds git, `gh` and the library to
`python:3.12-slim`, and each environment's image is built once on top of it. Each agent's image adds the
department's config, that agent's skills and its `uvx` MCP servers to its environment (R17). So a
deployed agent downloads neither, and those servers run offline. Packages install as root, and the
agent always runs as a normal user. The tag combines the department's commit, which includes its
environments and `vd.lock`, and the library version, so a change to either gives a new tag.

```mermaid
flowchart LR
    folder["Department folder<br/>project.yaml, agents,<br/>environments, skills"] --> validate["vd validate<br/>and the registry"]
    links["Linked skills<br/>at the commits in vd.lock"] --> validate
    validate --> build["vd build<br/>base image, environments,<br/>one image per agent"]
    build --> push["vd push<br/>with the user's Docker login"]
    validate --> chart["vd generate<br/>Helm chart"]
    push --> deploy["vd deploy<br/>preflight, then helm upgrade"]
    chart --> deploy
    deploy --> cluster
    subgraph cluster["Kubernetes cluster"]
        setup["Setup job<br/>creates tables, streams and queues"]
        natsPod[("NATS<br/>1 replica, 5Gi disk")]
        dbPod[("Postgres, optional<br/>1 replica, 10Gi disk")]
        desk["Desk<br/>vd ask, vd status, the live page"]
        token["GitHub App's key, optional<br/>renews a one-hour token"]
        mgrPod["Manager, 1 copy"]
        wrkPod["Worker, 0 to 3 copies"]
        keda["KEDA"]
        keda -->|"reads the queue backlog"| natsPod
        keda -->|"scales"| wrkPod
        desk --> natsPod
        mgrPod & wrkPod & desk --> dbPod
        token -->|"a file in each pod"| mgrPod & wrkPod
    end
```

**Figure 8:** From department folder to running cluster. `vd ship` runs build, push and deploy at
one version.

**Kubernetes runs it with Helm and KEDA.** `vd generate` writes a Helm chart with one deployment
per agent, an in-cluster NATS and, if wanted, an in-cluster Postgres (R16, R18). A setup job creates the queues after each install or upgrade, so
KEDA can watch them before any agent starts. By default KEDA scales workers from 0 to 3 copies as
tasks wait, and managers stay at 1; a manager with `always_on: false` scales between 0 and 1. `vd deploy`
stops if KEDA is missing, or if it is off and an agent would never start.

**A worker that is told to stop finishes its task first.** When there is less to do, Kubernetes picks which copy goes, and it can be
one at work. That copy takes no new task and has all but the last 30 seconds of the pod's 30 minutes to finish the one it has. After that its
run is cancelled and counts as one of the task's tries, and another copy goes on from the saved conversation and files. A manager stops at once:
its next copy resumes the conversation, and there is only one copy, so waiting would only make an upgrade slower.

**Secrets stay out of images, and the passwords out of agents' reach (R48).** The chart makes up the passwords of its NATS and Postgres at the
first install and keeps them. An agent's shell runs in the same container and as the same user as VD. So `vd run` removes both
passwords from its environment before it starts an agent, and tells Linux that no other process may look into its own (`passwords.py`).
No agent's pod has rights in the cluster. The key of the GitHub App is in one pod without agents, which may do one thing: replace the token in one secret
(R54).

Agents read their other keys from one shared Kubernetes secret plus an optional
per-agent one. Terraform samples for GCP and AWS
create the cluster, registry and KEDA; they are not part of the library (R19), and the cluster fee
alone is about $73 a month on either cloud.

## 8. When things fail, the lowest capable level handles it

Related decisions include [D01](#d01), [D51](#d51), [D62](#d62).

**Most failures are retried where they happen; the rest go up one level.** A crash mid-task also uses up an attempt: for a worker the records count
how often it started on the task, and for a manager NATS counts how often it delivered the message, restarts during a pause included. A manager's failed turn follows
the worker's rules but leaves the manager open.

| What fails | What happens |
| --- | --- |
| A model run errors or times out | Retried 3 times after 5, 10 and 20 s, then reported as blocked |
| The usage limit of the Claude plan is reached | Every agent pauses until it resets; nothing fails (section 5) |
| Claude cannot be reached, for a manager of work that started by itself (R61) | After those tries, once every 15 minutes for two hours, and the person is told once. Only then reported as blocked, so an outage does not end one goal after the other |
| A run hits its budget | Not retried; blocked, suggesting a bigger budget or a smaller task |
| A worker copy crashes | The task returns after 60 s; the agent's lock runs out after 30 s. The agent resumes its session, which is saved after every model turn, and gets its unpushed work back, at most a minute old |
| A copy freezes or loses its network, and comes back after another took over | It stops the agent's run, pushes nothing more and drops the result |
| Part of a session cannot be saved | Tried three times, then logged with the agent's id. The run goes on; if the agent resumes, that part is missing |
| A manager copy dies | Another copy becomes that manager on its next sweep and resumes the session |
| A manager's workspace cannot be prepared | Reported as blocked once the retries are used up; keeps trying and keeps the mail |
| A push is rejected | Rebase once and push again; a failure is noted in the result |
| Pre-commit hooks keep failing | Two tries, then commit without the hooks |
| A manager ends its turn with its scope open and nothing to wait for | VD wakes it, up to three times in a row; then reported as blocked, with the criteria that are not met |
| A change conflicts with main | Told to the agent that built it, before its pull request opens or after |
| GitHub does not answer | The change stays on its branch and is reported as blocked; the open pull requests are looked at again a minute later |
| NATS or Postgres is not up yet | In the cluster, wait up to 300 s, backing off from 1 s to 10 s |

**A manager that stops too early is woken (R65, `runtime/wake_ups.py`).** A manager sleeps until a message comes. So when it ends
its turn with its scope open and nothing is coming, nobody would wake it: no agent of its own is at work, no pull request can be merged, and
no answer is due. The runner checks that after each turn and puts a message in the manager's own mailbox, with how many times in a row this is.
The message is dropped when something else came first. After three times the runner checks the success criteria itself and reports the
scope as blocked with what it found. A manager that wrote to the person in its turn, or that is blocked, has said what it needs and is not woken.

**What cannot be retried becomes a manager's decision.** A blocked report arrives as a new turn
with the failure details. The manager retries with feedback, reassigns, splits the work again, or
asks the person, who is involved only for decisions or when limits are hit (R35).

## 9. How you know it works: events, status and an eval

Related decisions include [D58](#d58), [D62](#d62).

**Every runner reports what it does as events.** Each start, finish, block, failure and manager
turn becomes an event with the agent's id, its role and the cost. Nothing in VD reads them yet. They are
for the web dashboard of a deployed department, planned for later (R36).

**`vd status` reads the records.** It shows each agent on the open requests, and on those that finished in the
last 7 days: its state, how often Claude ran for it, the cost and the last report. `vd status <request id>`
shows every run of one request, however old: how long it took, how it ended and why it failed.
`no machine` means that work has started but no machine has it now: it is about to be retried or taken
over, or VD is not running. A cost that nobody knows, after a crash, shows as `-`, and the total says
how many are missing.

**`vd watch` shows it live.** It serves one page on 127.0.0.1, which asks every second for the records of each project it was
started with (`-p`, repeatable, all in one database), and draws all projects, one project's requests as swarms, one request as a stream over time, or agents at work as a wall. It reads the same records as `vd status`, plus the messages and the
newest tool in each working agent's session. For the wall it also reads the newest 40 entries of those sessions, and shows what
an agent says, the files it touches and the lines it writes. Commands, what they print, and what goes in a `.env` or key file stay
out, because they can hold a secret. A question counts as open until the person writes to the agent that asked. The page
has no sign-in, so it answers only when it is opened as localhost or a name
you gave it (`--name`, for a private network), and its database connection is read-only.

**A manager can look too.** `check_agents` shows it the same about the agents it started, in the middle
of its own turn. Each new turn also starts with that list.

**Tests run the whole department with scripted agents.** The suite runs the real runners, tools and
git, against an in-memory bus and a real NATS server, with scripts in place of the model. It covers,
for example, takeover after a hang, 4 attempts for a failing task, and a budget error tried once.

**The department eval checks what ends up on main.** Built on Inspect AI, each trial runs in a fresh
Docker sandbox, sends a request, and lets a model play the person. Graders then check what was delivered, not the steps:
did main move, how did the request end, do linters and hidden tests pass, did anything change that should not have. Each
task runs 3 trials of up to 30 minutes and $10; what counts is whether all of them pass. The first 22 tasks come in pairs, so
that asking, changing nothing and doing as told are each right in some and wrong in others.

**The graders are tested too.** Every task has a reference solution that must pass and wrong ones that must each fail
exactly the checks they should. That needs no model, and runs on every pull request that changes the evals.

**The eval has not proven much yet.** Six tasks have each passed one trial with real models (Dec 23), in 37 to 226
seconds and for $0.14 to $1.47 at API prices. Only `use-two-workers` used workers; in the others the manager did all of
the work itself. The other 16 of the first 22 have never had a real run. Three more came from the first long run (Dec 26), with
rubrics for an AI judge that count in the score. Each passed three trials on Opus 5.6, for about $1 to $2 each.

**A crash costs a worker at most its last minute of work.** `survive-a-crash` kills everything while two workers are at work. It first
showed that they started over without any memory. Since each turn is saved (R35), 3 of 3 trials passed (Dec 28), with no turn lost.
Unpushed work is copied once a minute, so a crash in a worker's first minute still loses its files.

## 10. Not built yet

Related decisions include [D22](#d22), [D29](#d29), [D40](#d40), [D42](#d42), [D47](#d47), [D49](#d49).

**A consistent architecture (R38) is partly built.** Agents, the code review and the standard's
automatic checks follow the project's written rules (section 4). The rest is not built. The manager
decides the conventions that pieces of work share (section 4). Every change is to fit the project's
architecture, from infrastructure down to functions. Managers do the design work themselves, and
each change is checked against the architecture before it merges. A project's
design decisions are kept in a table (R66), not in a full design document. Still open: how those checks cover
code that is not Python, how the system refuses changes to the conventions from other agents when
all share one GitHub token, and how the checks in the code repos are protected.

**A department can work as a GitHub App (R54, partly built).** `vd github-token` runs outside the agents' containers and is
the only part of VD that holds the App's private key. Every half hour it asks GitHub for a new one-hour token, limited to
the repos in project.yaml, or to `github_org`, and to the permissions agents need, and replaces it in a file. Containers get that file's folder
read-only, and `gh` in the images reads the file at every call, so git, VD and the agent's shell all have a fresh token
during long tasks. The key itself is never in the file.

**A department can work on a whole GitHub organization (R52, R54, partly built).** `github_org` in `project.yaml` takes the place of the list of
repos (`runtime/repos.py`):

- **GitHub's list is the only one.** VD asks for it before each task and each manager's turn, and when a manager names a repo it does not
  know. While GitHub does not answer, the last list holds. A GitHub App is asked for the repos it is installed on, any other login for the organization's.
- **The token covers the organization and nothing else.** It is made for the App's installation there, without a list of repos, so it covers new
  ones too. As everyone, the App can read public repos elsewhere.
- **A manager opens only the repos it needs,** with `open_repo`. Cloning a whole organization before every request and syncing it before every turn would take minutes.
  Its prompt lists the repos with their descriptions. Workers get the repos of their task, as always.
- **No task runs without a repo it needs.** A missing one is an error that is tried again and then reported. Only an agent that goes on after it had
  finished does without a repo of its earlier tasks that is gone, and is told so.
- **A repo can leave** by being deleted, archived, renamed or transferred. A renamed one is a new one to VD. Work in it ends with git's error and other work goes on. The manager of an open pull request there is told
  once and can finish without it. The pull request stays open in the records, because the repo, or VD's access to it, can come back.
- **Plans stay private.** VD uses no context repo in the organization that is public. Without one, the request says how to create it, waits and goes on by itself.

- **A manager creates a repo that the work needs** with `create_repo`, without asking a person. Workers and managers share
  one token, so it lacks the right to create. The tool asks `vd github-token` over NATS, outside the containers, which creates the repo with GitHub's
  "Repository creation" permission and renews the agents' token so that it covers the new repo. Without a GitHub App the tool uses the login it has. A new repo is private,
  because changes are not scanned for secrets yet (R58).
  `vd github-token` also creates the context repo when there is none.

**The standard setup of a new repo (R52), and several projects with an organization each (R54), are specified, not built.** Every new repo is
to be made the same way, by following the `repo-setup` skill that ships with VD. Each project has a GitHub organization of its own, made by a person,
and agents work in it as a GitHub App, with one-hour keys that reach nothing else. The App's master key stays out of
agents' containers. Projects' code repos are to be public, so VD is
to scan each change for secrets before it pushes it (R58).

**Many projects per department (R56, R57) are specified, not built.** One department is to work on several
projects, each with its own repos, requests and records, and each channel maps its places, such as a Slack workspace,
to a project, kept in the records. `project.yaml` is then to become `department.yaml`, which holds only the team (R13).

**The nightly cleanup (R39) is built, and has run for real once, without its skill.** The
`codebase-maintenance` skill has three jobs, each with its own schedule: it removes unused code, merges
duplicated code, and reports where the written rules and the code disagree. A repo that no department works on can run the same skill from a
GitHub workflow that agent-commons shares. This repo has that workflow, started by hand only.

**The backlog and the daily limit (R61, R62) are built, but have not run for real yet.** A goal cannot wait for another
goal, agents cannot add goals, and the list is not on the live page. Changing the limit takes a restart.

**The reviewer (R40) is new, and on for this repo since Dec 31.** A trial on three merged pull requests is in [its requirements](reviewer/requirements.md#risks). With `merged_by: vd`, VD
waits for its pass, and workers fix what it finds. Only tests have shown that so far. [How it works](reviewer/design.md).

**What was tried in a real Slack (R31).** Direct messages, mentions, the checklist, buttons and files in both directions work there (Dec 31). Stop,
"status", changed messages, the commands, the hello, listening and the list of people (R68, R72 to R80) are tested with a pretend Slack only. The
channel connects one workspace. All requests can reach all repos of the project, whoever asks and in whatever channel.

**The central database (R48) is built, apart from backups.** Postgres keeps the requests, agents,
tasks, runs, messages, locks and sessions; [Database design](database.md) has the tables. Agents cannot read its password on Linux; on
macOS without containers they can. The Postgres in the chart has one copy and no backups.

**Some planned backends and protections are missing.** NATS is the only bus, though R11 allows
others such as GCP Pub/Sub. The Terraform samples still create cloud buckets
for sessions, which Postgres keeps instead (R32). Agents share one GitHub token, while R7
asks for one identity per agent.

**How well the department does real work is still unknown.** Every mechanism above is covered by
tests with scripted agents, but only six real requests have been run through the department eval. Those runs, more than this design, will show
whether it holds up.

## Where it lives

| Folder under `src/vdept/` | What it does |
| --- | --- |
| `cli.py` | The `vd` command |
| `department/` | Loads and validates a department, its environments, routes and relationships; compiles the registry; gathers the agents' skills |
| `messages/` | The message format and every derived name: subjects, mailboxes, branches, images |
| `runtime/` | The manager and worker runners, their tools, plans and success criteria |
| `records/` | Requests, agents, tasks, runs, messages, locks and sessions: Postgres, or in memory for tests; the local Postgres |
| `backends/` | The bus: NATS, or in memory for tests |
| `harness/` | The model loop: the Claude Agent SDK, or scripted agents for tests |
| `git.py` | Clones, branches, commits and pushes |
| `passwords.py` | Keeps the passwords of Postgres and NATS from the agents' shells |
| `cluster.py` | Writes a Kubernetes secret from inside the cluster |
| `github.py` | Pull requests on GitHub, through `gh` |
| `files.py` | Writing a file in one step |
| `channels/` | The terminal channel (`vd ask`, `vd reply`), the Slack channel (`vd slack`), `vd status` and the live page (`vd watch`) |
| `deploy/` | Images, the Helm chart, deploy and ship |
| `templates/` | The starter department and the chart's fixed templates |

## Design decisions

This table keeps the choices, reasons and alternatives together. The earliest entries came from the Dec 5–8 discussions. Dates in individual rows identify later decisions. Each R ID links to the behavior the choice supports. A dash means no alternative was recorded.

Rows marked planned, open or deferred describe work still under consideration or awaiting implementation. [Section 9](#9-not-built-yet) covers known gaps. Keep D IDs stable. When replacing a decision, link its successor and preserve the original reason.

| ID | Requirements | Decision | Why | Alternatives considered |
| --- | --- | --- | --- | --- |
| <a name="d01"></a>D01 | [R22](requirements.md#r22), [R32](requirements.md#r32), [R48](requirements.md#r48) | Use a PostgreSQL lease per agent. Check its increasing lock number on every save. | Only one copy can commit state. After a takeover, even a process with the same machine name cannot save stale work. See [locking](database.md#4-locks-one-machine-per-agent). | — |
| <a name="d02"></a>D02 | [R22](requirements.md#r22), [R32](requirements.md#r32) | Expire the lease after 30 seconds and renew every 10 seconds using database time. | Expiry frees abandoned work. Database time avoids clock skew. The repo gives no reason for the exact intervals. | — |
| <a name="d03"></a>D03 | [R32](requirements.md#r32), [R44](requirements.md#r44), [R48](requirements.md#r48) | Store sessions through a replaceable adapter in PostgreSQL alongside work records and locks (Dec 18). | One backup can cover work and session history. Operators still own backups. Retention defaults remain open. | Sessions in an object storage bucket (replaced) |
| <a name="d04"></a>D04 | [R2](requirements.md#r2), [R11](requirements.md#r11), [R48](requirements.md#r48) | Use NATS for messages behind a replaceable pub/sub interface. Keep authoritative state in PostgreSQL and artifacts in Git. | A signal can be delivered again after a crash without making the bus the source of truth. NATS is the only backend today. GCP Pub/Sub and Redis were examples of possible alternatives. | — |
| <a name="d05"></a>D05 | [R14](requirements.md#r14), [R15](requirements.md#r15), [R23](requirements.md#r23) | Clone the assigned repos into `workspace/repos/` for every task. Keep source out of agent images. | Each task has its own working tree. Branches let a second agent pick up the same change on a different machine. A node cache remains an option if cloning becomes slow. | Shared repos volume (rejected) |
| <a name="d06"></a>D06 | [R16](requirements.md#r16), [R18](requirements.md#r18) | Make `generate` write a chart. Only a user invoking `deploy` or `ship` applies it through VD. | Users can inspect the output and deploy it themselves with their own credentials. | Library deploys for users (like Wix) (rejected) |
| <a name="d07"></a>D07 | [R16](requirements.md#r16), [R19](requirements.md#r19) | Target Kubernetes through Helm. Use kind or minikube for local cluster deployments. | One deployment format covers local and hosted clusters. Direct development runs have a separate path. | Docker Compose (dropped) |
| <a name="d08"></a>D08 | [R18](requirements.md#r18) | Keep image builds and chart generation as separate commands. | Each output can be produced independently. | Merge generate into build (rejected) |
| <a name="d09"></a>D09 | [R17](requirements.md#r17), [R27](requirements.md#r27), [R42](requirements.md#r42) | Build agent images from a common base, an environment layer and the agent file. Custom Dockerfiles belong to environments. Set the registry in Helm `values.yaml`. | Agents can share installed packages while keeping their own configuration. Environment boundaries remain open under R42. | — |
| <a name="d10"></a>D10 | [R5](requirements.md#r5), [R10](requirements.md#r10), [R17](requirements.md#r17) | Tag images with the department commit, optional `-dirty`, library version and library hash. Allow `--version` to replace the tag (Dec 10). | Changes to the library or the committed skill lock file produce new tags. | — |
| <a name="d11"></a>D11 | [R18](requirements.md#r18), [R19](requirements.md#r19), [R20](requirements.md#r20) | Generate KEDA rules per role from queue depth. Both Terraform samples install KEDA via Helm (Dec 10). Set role limits in `values.yaml`. | Queued work can start copies even when a role has scaled to zero. Both samples use in-cluster NATS pending a managed backend. | — |
| <a name="d12"></a>D12 | [R9](requirements.md#r9), [R25](requirements.md#r25), [R30](requirements.md#r30) | Keep orchestration in manager files. Share a team as a folder of Markdown agent files with YAML headers (Dec 17). | The same files define and distribute the team. They replace the earlier per-agent folders with `soul.md` and `agents.md`. | Orchestration templates (removed) |
| <a name="d13"></a>D13 | [R13](requirements.md#r13), [R24](requirements.md#r24), [R26](requirements.md#r26), [R28](requirements.md#r28), [R29](requirements.md#r29) | Compile a read-only registry at build time from agent definitions and optional relationships. Validate references first. For example, `agent: ui-designer` can limit `can_message` to `[manager, backend-dev]`. | All copies discover the same names, capabilities and permissions without maintaining another editable list. | — |
| <a name="d14"></a>D14 | [R2](requirements.md#r2), [R24](requirements.md#r24), [R29](requirements.md#r29) | Allow direct messaging by default. Enforce optional sender lists from the team configuration. | Users can choose a hierarchy or allow peers to communicate directly. | Hub and spoke: only the manager talks to humans and other agents (replaced)<br>Hierarchy enforcement in the core (left out) |
| <a name="d15"></a>D15 | [R9](requirements.md#r9), [R41](requirements.md#r41) | Define roles by capability. Package specialist knowledge as skills. | Fixed job titles added cost without a demonstrated gain in the original decision. See [Unhobbling agent harnesses](https://claude.dev/blog/unhobbling-agent-harnesses/) (Dec 2026). | Agents modelled on job titles (system architect, developer, QA, reviewer) (replaced) |
| <a name="d16"></a>D16 | [R3](requirements.md#r3), [R22](requirements.md#r22), [R24](requirements.md#r24), [R30](requirements.md#r30) | Require one generic manager role. Start with one customizable general worker role. | Planning, ownership and failure handling all need a manager. Scopes can use different copies of the same role. | Manager as an ordinary sample role (rejected) |
| <a name="d17"></a>D17 | [R3](requirements.md#r3), [R12](requirements.md#r12), [R22](requirements.md#r22) | Have the manager plan and execute its scope, delegating only when useful. | The manager can do small work directly and split independent work without a mandatory handoff. | Separate project planner role (merged)<br>Mandatory delegation: the manager never does the work itself (replaced) |
| <a name="d18"></a>D18 | [R3](requirements.md#r3), [R22](requirements.md#r22), [R59](requirements.md#r59) | Split work by the context each piece needs. Keep implementation and testing together. Run independent alternatives in parallel when useful. | The author already knows the code. Exploring alternatives can improve coverage but also increases cost and may take longer. See [Multi-agent systems](https://claude.com/resources/articles/building-multi-agent-systems-when-and-how-to-use-them) (Jan 2026). | — |
| <a name="d19"></a>D19 | [R12](requirements.md#r12), [R14](requirements.md#r14), [R23](requirements.md#r23) | Keep one manager-owned `workspace/context/<req>/<scope>/plan.md` per scope. Use Git to reject conflicting updates. | A manager can resume its own work. Anyone joining can find owners, dependencies, specs, branches, status and pull requests without a second task board. | One plan per request (replaced) |
| <a name="d20"></a>D20 | [R9](requirements.md#r9), [R38](requirements.md#r38), [R41](requirements.md#r41) | Use the system-design skill when needed. Managers own shared design choices. The Dec 14 project architect was folded into management on Dec 22. | A separate architect needed the same access, tools, model and environment as a manager. Routing every change through one agent would delay all teams. | One system architect per scope (replaced)<br>An architect shapes every change (rejected)<br>A separate architect agent (replaced) |
| <a name="d21"></a>D21 | [R38](requirements.md#r38), [R50](requirements.md#r50), [R53](requirements.md#r53), [R55](requirements.md#r55) | Apply one `code-standard` skill plus repo instructions. Block new violations and list existing ones (Dec 22). | A shared standard keeps expectations stable across sessions. Existing violations can be fixed without blocking unrelated work. Automated checks cover Python today. | The architect defines best practice for each project (rejected) |
| <a name="d22"></a>D22 | [R38](requirements.md#r38), [R55](requirements.md#r55) | Record conventions and human corrections in repo instructions. Plan to enforce who may change them (Dec 22). | A writer could otherwise relax a rule to pass its own change. Agents still share a token, so enforcement remains open. | Only a convention stops other agents editing the architecture record (rejected) |
| <a name="d23"></a>D23 | [R38](requirements.md#r38), [R60](requirements.md#r60) | Defer a separate architecture document for each managed project. Use its requirements and repo instructions first (Dec 22). Since Dec 26 a table of design decisions is kept too ([D74](#d74)). | Managers already have a behavior specification. The first long run showed that this was not enough: its design choices ended up in the requirements, and nobody decided how the app should look. | A central document of the system's design (left out) |
| <a name="d24"></a>D24 | [R34](requirements.md#r34) | Make first-principles reasoning an optional skill and leave it off in the sample. | Forcing every session through a fixed recipe added cost without a demonstrated improvement in the original decision. See [Unhobbling agent harnesses](https://claude.dev/blog/unhobbling-agent-harnesses/). | A first-principles recipe in every manager's prompt (replaced) |
| <a name="d25"></a>D25 | [R10](requirements.md#r10) | Accept local skill folders and links to any GitHub repo. Pin linked commits in a versioned lock file (Dec 17). | A team can start without creating a shared repo. Explicit upgrades keep builds repeatable. See [ant apply](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/apply). | One commons repo that every skill and MCP server comes from (replaced) |
| <a name="d26"></a>D26 | [R5](requirements.md#r5), [R10](requirements.md#r10) | Copy skill folders and install pinned MCP packages during the image build. Read secrets from environment variables and run packaged servers inside the agent container. | Skills work across providers without contacting GitHub or needing a download token at task start. An agent's local servers share only its access. | Fetch skills at every task start in the cluster (replaced)<br>Claude Code plugin seed (CLAUDE_CODE_PLUGIN_SEED_DIR) for skills in images (not needed) |
| <a name="d27"></a>D27 | [R10](requirements.md#r10) | Expose the SDK's WebFetch and WebSearch through `web: true` (Dec 11). | The SDK already supplies both operations. | A web MCP server (an MCP fetch server) (removed) |
| <a name="d28"></a>D28 | [R10](requirements.md#r10) | Keep skills in the image. Defer per-user delivery over MCP. | The department shares skills. At the time of the decision the SDK could not load them from MCP. | Skills served over MCP (deferred) |
| <a name="d29"></a>D29 | [R9](requirements.md#r9), [R12](requirements.md#r12), [R59](requirements.md#r59) | Managers list the test cases in the plan with the `test-plan` skill before they write code themselves, and for workers at the latest while these build (Dec 30). The author writes tests and adds missing cases (Dec 22). | A separate tester would need the manager's context. Having a second perspective on cases helps catch omissions shared by the code and its tests. | A tester agent writes the test plan (rejected)<br>The worker alone decides what to test (replaced)<br>Always before assignment (replaced Dec 30: workers waited for it) |
| <a name="d30"></a>D30 | [R33](requirements.md#r33), [R50](requirements.md#r50) | Trigger review in the runner for every change, including a manager's own work (Dec 19). | Review should happen even when the author forgets to request it. A change whose review cannot run, also after a second try, goes to the manager and opens no pull request by itself (Dec 23). | A review only where the manager thinks it is worth its cost (replaced) |
| <a name="d31"></a>D31 | [R22](requirements.md#r22), [R50](requirements.md#r50) | Start a fresh read-only reviewer beside the author, with the task, plan and diff. Exclude the author's reasoning. | A manager reviewing its own plan can miss mistakes and delay workers. Local review avoids another machine and handoff. See [Claude Code review](https://claude.dev/blog/solving-code-review-at-anthropic/) (Oct 2026). | The manager reviews every change (rejected)<br>The code reviewer runs as its own role, on its own machine (rejected) |
| <a name="d32"></a>D32 | [R40](requirements.md#r40), [R51](requirements.md#r51) | Reserve GitHub merges for a separate PR bot (Dec 19). A person merges until it is ready (Dec 21). Replaced by [D82](#d82). | The same risk and approval rules apply regardless of who opened the PR. The old internal reviewer was removed Dec 21. Its [last version](https://github.com/matiascshaha/virtual-agentic-departments/tree/85d5ce1) remains available. | Managers merge to main (replaced) |
| <a name="d33"></a>D33 | [R23](requirements.md#r23), [R51](requirements.md#r51) | Use one branch from current main and one PR per independently deliverable piece (Dec 19). | Small changes are easier to review and undo. Ready work can merge before the slowest piece finishes. | One pull request for a whole request (replaced) |
| <a name="d34"></a>D34 | [R15](requirements.md#r15), [R53](requirements.md#r53), [R55](requirements.md#r55) | Treat pre-commit hooks as best-effort feedback only. Ignore repo hooks as a source of mandatory checks (Dec 22). | Hook installation can fail. The runner can still save leftover work without treating it as verified. | Run a repo's own hooks (rejected) |
| <a name="d35"></a>D35 | [R50](requirements.md#r50), [R53](requirements.md#r53), [R55](requirements.md#r55) | Run mandatory checks from the runner regardless of model or repo settings. | Models can skip instructions, repo hooks can be absent, and provider-specific settings do not cover every model. Worker checks are built. Manager checks remain pending. | Tell agents to run the checks, in CLAUDE.md or their prompt (rejected)<br>Each repo's own hook file (`.claude/settings.json`) runs its checks (rejected) |
| <a name="d36"></a>D36 | [R53](requirements.md#r53) | Use `scripts/check.sh` from main. Allow it to delegate, e.g. `exec make check` (Dec 20). Fall back to the change's script only if absent on main. | One entry point avoids guessing and stops a change from quietly replacing its own check command. Consider configuration only if a repo cannot host the file. | VD guesses a repo's checks from its files (package.json, Makefile) (rejected) |
| <a name="d37"></a>D37 | [R52](requirements.md#r52) | Plan to automate repo setup through the bundled `repo-setup` skill (Dec 20). | Every new repo should follow the department's rules from its first change without waiting for a person. | A person approves each new repo (rejected) |
| <a name="d38"></a>D38 | [R10](requirements.md#r10), [R52](requirements.md#r52), [R54](requirements.md#r54) | Only managers have a tool to create repos. `vd github-token`, which holds the App's key anyway, creates them (Dec 24). | All agents share one token, so a right in it would not be for managers only, and a new repo needs a renewed token at once. "Repository creation", a GitHub permission since October 2026, cannot delete a repo. | Managers create repos through the GitHub plugin, with a token that may also delete them (planned Dec 21, replaced) |
| <a name="d39"></a>D39 | [R52](requirements.md#r52), [R54](requirements.md#r54) | Plan to import existing repos by organization transfer. Discover missing repos before each task (built Dec 24, with `github_org`) and apply missing setup by PR (Dec 20–21, planned). | A record alone cannot grant GitHub access. Discovery also catches a manager's missed notification. | Adding an existing repo with a command or a database entry (rejected) |
| <a name="d40"></a>D40 | [R13](requirements.md#r13), [R37](requirements.md#r37), [R48](requirements.md#r48), [R52](requirements.md#r52), [R56](requirements.md#r56) | Move project names, repo lists and shared library assignments into project records. Keep the team in `department.yaml` (Dec 20–21). Keep deployment settings in Helm `values.yaml`. | A department can serve multiple projects and add repos without rebuilding images. Today `project.yaml` describes a single project. With `github_org` its repos are not listed anywhere: GitHub is asked each time, because a copy could only be older (Dec 24). | Repos listed in project.yaml (replaced)<br>One project.yaml for both the team and the project (replaced) |
| <a name="d41"></a>D41 | [R15](requirements.md#r15), [R56](requirements.md#r56) | Have managers name repos per task (Dec 21). Today the runner also takes repos from the agent file. | One reusable agent can need a different set of repos for every project. | Each agent's file lists the repos it needs (replaced) |
| <a name="d42"></a>D42 | [R4](requirements.md#r4), [R56](requirements.md#r56) | Plan to serve multiple projects from a single deployed department (Dec 21). | Sharing the deployment avoids rebuilding the same agents and operating a separate bus, database and managers for every project. | One department per project, as today (replaced) |
| <a name="d43"></a>D43 | [R54](requirements.md#r54), [R56](requirements.md#r56) | Plan for a person to create one GitHub organization per project (Dec 21). A department with one project can name its organization (built Dec 24). | Project credentials can be limited to one organization, keeping other projects out of reach. | One GitHub organization for all of a department's projects (rejected) |
| <a name="d44"></a>D44 | [R56](requirements.md#r56), [R57](requirements.md#r57) | Bind each Slack workspace permanently to one project. Split requests across projects at the channel boundary (Dec 21, planned). | An agent handling one request should never need another project's credentials. | One request that covers two projects (rejected) |
| <a name="d45"></a>D45 | [R47](requirements.md#r47), [R57](requirements.md#r57) | Use `VD_PROJECT` to select the terminal project (Dec 21, planned). The folder on one computer identifies the latest conversation (Dec 18, built). | A folder can identify a follow-up without accidentally creating a new project when someone changes directories. | In a terminal, the folder decides the project (rejected) |
| <a name="d46"></a>D46 | [R31](requirements.md#r31), [R56](requirements.md#r56), [R57](requirements.md#r57) | Plan to start a project on the first request in an unmapped Slack workspace. Wait for organization access and resume automatically (Dec 21). | A dedicated setup command would add a step to every project and be awkward to invoke from Slack. | A person starts each project with a command (rejected) |
| <a name="d47"></a>D47 | [R7](requirements.md#r7), [R23](requirements.md#r23), [R54](requirements.md#r54) | Plan to install one GitHub App per project organization and issue renewable one-hour installation tokens (Dec 21). `vd github-token` issues them for the repos in project.yaml or for `github_org` (Dec 24). A shared fine-grained `GH_TOKEN` still works. | The App separates agent PRs from human approvals and limits access without manually rotating a second account's tokens. The process that makes tokens holds the master key, outside the agents' containers. | Agents use the person's own GitHub login (rejected)<br>A second GitHub account, with a token for each project (rejected) |
| <a name="d48"></a>D48 | [R14](requirements.md#r14), [R40](requirements.md#r40), [R54](requirements.md#r54) | Plan for public code repos with protected main and one private context repo per project (Dec 21). | The team chose public code repos for branch protection on the free plan. Managers push plans directly, so the private context repo has different needs. | Private repos for projects' code (not chosen) |
| <a name="d49"></a>D49 | [R54](requirements.md#r54), [R58](requirements.md#r58) | Plan to scan every commit before VD pushes and enable GitHub push protection (Dec 21). | Host protection can miss plain passwords or be bypassed. Direct agent pushes bypass VD's scan. Coverage with App credentials remains unverified. | Only GitHub's push protection against leaked secrets (rejected) |
| <a name="d50"></a>D50 | [R43](requirements.md#r43), [R54](requirements.md#r54) | Defer routing every GitHub call through a credential service. Keep the App master key outside agent containers in the planned design. | Mediating all calls would keep even task credentials away from agents but requires more work. See [Managed Agents vaults](https://platform.claude.com/docs/en/managed-agents/vaults). | No GitHub key near agents: a service makes every GitHub call for them (deferred) |
| <a name="d51"></a>D51 | [R1](requirements.md#r1), [R4](requirements.md#r4), [R8](requirements.md#r8), [R20](requirements.md#r20), [R35](requirements.md#r35) | Default to persistent managers and ephemeral workers (Dec 17). Limit each runner to one task at a time. | Managers retain context across requests. Workers can scale to zero when idle, and a one-copy limit serializes work for a role. | — |
| <a name="d52"></a>D52 | [R2](requirements.md#r2), [R3](requirements.md#r3), [R21](requirements.md#r21), [R45](requirements.md#r45), [R46](requirements.md#r46) | Generate IDs from role plus a random suffix (Dec 18). Route by configured result rules or `reply_to`. Deliver addressed messages through the agent mailbox. For example, route a worker’s `done` result to its manager. | Labels can be reused. A stable ID keeps replies and resumed work attached to the right agent across copies. | — |
| <a name="d53"></a>D53 | [R3](requirements.md#r3), [R45](requirements.md#r45), [R49](requirements.md#r49) | Use direct messages and manager-only announcements. Record lasting decisions in the plan. | Late joiners miss live broadcasts. Shared boards risk amplifying a wrong conclusion. See [multi-agent governance](https://www.anthropic.com/research/multi-agent-governance). | — |
| <a name="d54"></a>D54 | [R33](requirements.md#r33), [R49](requirements.md#r49), [R51](requirements.md#r51) | Treat a code dependency as ready when merged to main (Dec 19). Run scope-wide commands at scope completion, after piece-level gates (Dec 20). | A waiting team can use merged code. Scope commands can fail while other pieces are still unfinished. | — |
| <a name="d55"></a>D55 | [R40](requirements.md#r40), [R47](requirements.md#r47), [R51](requirements.md#r51) | Read GitHub for PR events about once per minute while a manager runs (Dec 22). | The external bot only needs to interact with GitHub. VD also sees human comments and can resume the original author. | — |
| <a name="d56"></a>D56 | [R38](requirements.md#r38), [R39](requirements.md#r39) | Schedule nightly work in VD using the `codebase-maintenance` skill from agent-commons (Dec 23). `vd start-due` sends the requests, run by a Kubernetes CronJob per schedule or by the machine's own scheduler, and unused code, duplicated code and written rules each have a schedule (Dec 24). | Replacing the brief per-repo workflow avoids storing a Claude token on GitHub for every project. Watching the clock is not a manager's job; it was for a few hours on Dec 23. Repos outside VD can still use the standalone workflow. | — |
| <a name="d57"></a>D57 | [R12](requirements.md#r12), [R14](requirements.md#r14), [R60](requirements.md#r60) | Keep one `requirements.md` in each project's context repo. Managers maintain it with the `requirements-doc` skill (Dec 22). | Concurrent requests see new requirements before planning. Removing dropped requests prevents stale instructions. Compliance currently relies on agent instructions. | — |
| <a name="d58"></a>D58 | [R36](requirements.md#r36), [R44](requirements.md#r44), [R48](requirements.md#r48) | Use PostgreSQL locally and in deployments (Dec 18). `vd dev-server` starts an installed server or the official Docker image. | Local runs exercise the deployed record model. History stays until deleted. See [local setup](database.md#8-postgres-on-your-own-machine) and [self-hosted Managed Agents](https://platform.claude.com/docs/en/managed-agents/self-hosted). | — |
| <a name="d59"></a>D59 | [R2](requirements.md#r2), [R6](requirements.md#r6), [R31](requirements.md#r31), [R47](requirements.md#r47) | Use a channel adapter per platform. In Slack a thread is a conversation. An agent ID prefix addresses a specific agent, e.g. `worker-1a2b3c4d5e: yes`. Configure the adapter, manager and Kubernetes secret in the team definition. | People can reply without looking up IDs while retaining the option to reach a particular worker. Only Slack direct messages have been used in a real workspace. Agents that need Slack tools use the agent-commons Slack plugin with the bot token. | — |
| <a name="d60"></a>D60 | [R5](requirements.md#r5), [R42](requirements.md#r42), [R1](requirements.md#r1) | Model environments as reusable containers with package lists or Dockerfiles and network policy. Isolate each session in its own container except for always-on roles. This design is open. | Multiple agents can reuse an environment while retaining independent tools and context. See [Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview). | — |
| <a name="d61"></a>D61 | [R26](requirements.md#r26), [R27](requirements.md#r27), [R30](requirements.md#r30) | Derive names from department and agent names. Validate generated configuration before build or deployment. | Missing managers and broken references can be caught before deployment. Users need no hand-written addresses. | — |
| <a name="d62"></a>D62 | [R35](requirements.md#r35), [R36](requirements.md#r36) | Record each run and cost, retry transient failures with backoff, and checkpoint progress at turn boundaries. Publish started, done, blocked, failed and cost events. | Operators can see what was tried and how much it cost. A replacement can resume from saved progress. | — |
| <a name="d63"></a>D63 | [R38](requirements.md#r38), [R50](requirements.md#r50), [R55](requirements.md#r55) | Give reviewers repo instructions from main. For Claude, load applicable `CLAUDE.md` files with `AGENTS.md` fallback (Dec 22). | A proposed change could edit the rules used to assess it. Other providers still need equivalent handling. | — |
| <a name="d64"></a>D64 | [R63](requirements.md#r63), [R39](requirements.md#r39) | Ask GitHub every 5 minutes which jobs fail on main (Dec 23), with `vd start-due` and not in the managers (Dec 24). Save what was acted on in the same transaction as the request it led to. | A department on somebody's own machine has no address that GitHub can reach. Asking shows how main is now, so nothing is lost while VD is off. Jobs count and not runs, because GitHub also calls a run failed when it had no machine for a job. | GitHub tells VD with a webhook (rejected: it needs a public address, and what is sent while VD is off is lost) |
| <a name="d65"></a>D65 | [R61](requirements.md#r61), [R39](requirements.md#r39) | Keep the backlog as a table in the records and edit it with commands, not a model (Dec 23). `vd start-due` starts the next goal every 5 minutes, not the managers (Dec 24). Save the goal's request, manager and task in one transaction. | Changing the list is instant and free, and works while no agent runs. Looking for room is not a manager's job. The transaction keeps a goal from starting twice. | The managers look for room (replaced) |
| <a name="d66"></a>D66 | [R61](requirements.md#r61) | Work on one goal at a time by default and start nothing new while five wait for the person (Dec 23). VD itself says when a goal rests without a result. | Reviews and answers are the scarce part, so more finished work would only pile up. Agents can forget to report. | — |
| <a name="d67"></a>D67 | [R62](requirements.md#r62), [R4](requirements.md#r4) | Hold only work that started by itself, between pieces of work, once today's runs cost the limit (Dec 23). Count a run without a known cost by its cap and how long it ran. | The person's own requests should never be refused. Stopping a run midway would lose work that was paid for. | — |
| <a name="d68"></a>D68 | [R64](requirements.md#r64), [R20](requirements.md#r20), [R23](requirements.md#r23) | Keep the places of the agents at work and the files they are in with the agents' locks in the records, under one number (Dec 23). Leave one place for managers. | It holds over all processes and machines, and a crashed machine frees its places by itself. Without the kept place, long tasks could hold back every question and message. | A number of copies per role (kept as an option: it did not limit managers); only instructions about files (replaced: two requests do not know of each other) |
| <a name="d69"></a>D69 | [R64](requirements.md#r64), [R35](requirements.md#r35) | Pause every agent at the usage limit of the Claude plan and try again at least every 30 minutes (Dec 23). | Retries ran out within a minute, and one limit made nearly every open task fail. A refused run costs nothing, and the limit can be lifted early. | A pause for each model (open) |
| <a name="d70"></a>D70 | [R2](requirements.md#r2), [R64](requirements.md#r64) | Let workers write to the person only to ask or to answer (Dec 23). Everything else goes in their report. Since [D94](#d94) they may also send the files that they made. | With more agents, progress messages would bury the questions that need the person. | — |
| <a name="d71"></a>D71 | [R40](requirements.md#r40), [R51](requirements.md#r51) | Let VD merge on GitHub until the PR bot does, off by default (Dec 24). Keep it in one file. It stays, because the reviewer never merges ([D82](#d82)). | Each merge waited for the person, and so did every piece that builds on it. The person builds the bot separately and then removes this. | Only a person merges until the bot is ready (still the default) |
| <a name="d72"></a>D72 | [R65](requirements.md#r65) | Wake a manager with a message in its own mailbox, at most three times in a row (Dec 24). The manager checks the criteria, not the runner. | It uses the same queue, limits and saved session as any other message. The criteria can take half an hour to run, and `finish` runs them anyway. | A timer that looks at every open scope (rejected: the end of a turn is the only moment it can happen) |
| <a name="d73"></a>D73 | [R53](requirements.md#r53), [R40](requirements.md#r40) | With `merged_by: vd`, a repo without `scripts/check.sh` fails the checks (Dec 25). | In the first long run, two workers reported a failing test, and VD merged both changes, because nothing had run the tests. A new repo has no checks on GitHub either. | Let VD guess the command from package.json or the like (rejected in D36); only tell the managers to add the script (done too, but nothing enforces it) |
| <a name="d74"></a>D74 | [R66](requirements.md#r66), [R60](requirements.md#r60), [R38](requirements.md#r38) | Keep one `design-decisions.md` next to `requirements.md` in each project's context repo, written by managers (Dec 26). Share it with `update_plan`. | Design needs a place of its own to stay out of the requirements. A table is short enough to read before every plan. Saving the plan already pushes the context repo, so no new tool is needed. | A section in `requirements.md` (rejected: it mixes design into it again)<br>A full design document per project (still deferred, [D23](#d23))<br>Only in each request's plan (rejected: later requests do not read it) |
| <a name="d75"></a>D75 | [R50](requirements.md#r50) | Ask a worker to read its own change once, in the answer to `finish_task` (Dec 30). | Instructions read before the code was written are far away by the end. The answer to a call reaches the agent at the right moment, with its session warm, and costs seconds. A review that blocks costs minutes. | A line in the worker's prompt (it was there: "Follow the code standard")<br>Review less strictly (rejected: what it finds is right) |
| <a name="d76"></a>D76 | [R50](requirements.md#r50) | A later review of the same change blocks only over what is not fixed, what the fix brought in and wrong results (Dec 30). | Two reviewers never find exactly the same, so full reviews one after the other keep finding something. The change waits for each. What a later one finds still reaches the manager as a suggestion. | Every review looks at everything again (replaced)<br>Only check the fixes (rejected: a bug found late still has to block) |
| <a name="d77"></a>D77 | [R10](requirements.md#r10) | Give new managers and workers Anthropic's `frontend-design` skill, linked from its own repo (Dec 30). The manager decides the look once, in its plan. The agents' files tell them to choose where the skill says to confirm with the client. | The first app that VD built had no design at all. Several workers with the skill and no shared look would each invent their own. Agents run for hours and should not wait for a person. | A changed copy in agent-commons (it would miss Anthropic's updates)<br>A separate designer agent (the skill needs no other access or environment) |
| <a name="d78"></a>D78 | [R16](requirements.md#r16), [R18](requirements.md#r18) | Run the cloud's chart on a kind cluster on the person's machine, with one small values file per cluster (Dec 30). | A setup of its own for the Mac hid what only happens in a cluster, such as a pod that dies or is told to stop. kind needs only Docker, is free, and GitHub's runners have it, so the same test runs there. | A container per role with a script, as on the Mac since Dec 24 (still works)<br>k3d (would do too, but the docs named kind already)<br>Docker Desktop's own Kubernetes (needs clicks in an app) |
| <a name="d79"></a>D79 | [R48](requirements.md#r48) | Hide the passwords of Postgres and NATS inside VD's own process (Dec 30). Helm makes them up. | It needs no second user, no extra container and no root. It works in every Linux container, also outside a cluster. | Agents as another user in the container (needs root to switch, and their files change owner)<br>A second container per pod for the agent (twice the moving parts, and the agent SDK expects one)<br>A person types the passwords (rejected: one more step, and weaker) |
| <a name="d80"></a>D80 | [R31](requirements.md#r31), [R36](requirements.md#r36) | Give the chart a pod for the person, the desk, with `vd ask`, `vd status` and the live page (Dec 30). | Nothing in the cluster has to be open to the outside, and the person's machine needs no password. `kubectl` already checks who may enter. | Port forwards to NATS and Postgres (the person would need both passwords) |
| <a name="d81"></a>D81 | [R16](requirements.md#r16), [R48](requirements.md#r48), [R54](requirements.md#r54) | Keep secrets in a secret manager, and let External Secrets copy them into every cluster, also a local one, where it reads Bitwarden (Dec 31). | One place to change a value, one way to fetch it, and none in git. Matias keeps the GitHub App's key and Slack's tokens in Bitwarden already. | A script on the local cluster (built and dropped the same day: Matias wants one method)<br>Bitwarden's own operator (a second method beside the cloud's)<br>Typing values into the cluster (still works) |
| <a name="d82"></a>D82 | [R40](requirements.md#r40) | Make the PR bot an agent of VD again, of a third kind, the reviewer (Dec 31). It has its own GitHub App, finds its work on GitHub, and never merges. | It was split off to run as a GitHub Action for any repo. As a program of our own it needs what VD has: Claude sessions, their cost in the records, containers. Its own App and no work from managers keep it independent. The article it follows has it post findings, not approvals. | A separate repo (Dec 19 to 31: it would copy much of VD)<br>A worker with a reviewer's prompt (one session, so no votes, and it can change code)<br>Anthropic's Code Review or GitHub Action (Matias wants to build it) |
| <a name="d83"></a>D83 | [R30](requirements.md#r30), [R40](requirements.md#r40) | Add an agent only for what needs something a worker does not have: another environment, other access or another model. Otherwise add a skill to a worker (written down Dec 31). The reviewer is an agent because of its access: its own GitHub identity, and no way to change code. | Each agent more is an image, a queue and a choice for the managers. A skill costs none of that. | An agent for each specialty, such as testing or design (rejected) |
| <a name="d84"></a>D84 | [R40](requirements.md#r40) | Look for problems in four Claude sessions at the same time, each with one question: does it solve its problem, does it fit the system, does it break something else, does it open a security hole. Three others vote on each finding, and two must agree (Dec 31). | A session with one question looks deeper, and the votes drop false alarms. Anthropic's article does it this way. | One session that finds and judges (rejected: it defends its own findings) |
| <a name="d85"></a>D85 | [R40](requirements.md#r40) | Ask GitHub for new commits once a minute, through the reviewer's own GitHub App (Dec 31). A webhook takes over when there is a web server. | It needs no address that is open to the internet. | A GitHub Action (rejected: it ties the reviewer to GitHub's runners)<br>A webhook now (needs a web server) |
| <a name="d86"></a>D86 | [R40](requirements.md#r40), [R35](requirements.md#r35) | The reviewer's sessions get no shell, web or GitHub token. Code counts the votes, posts and passes or fails (Dec 31). What the reviewer knows about a commit is hidden in its own check on that commit. | Words in a change can mislead a session at most, not make it act. The memory survives a restart without a table, and only its App can change it. | A table in the records (more to keep in step with GitHub) |
| <a name="d87"></a>D87 | [R40](requirements.md#r40) | Count a trusted person as one approval on a pull request that they opened and Claude wrote for them (Dec 31). It goes by the commits' author on GitHub. | GitHub lets nobody approve their own pull request, so these could never pass. Anthropic does the same: whoever directs the agent answers for the change. With `most_people: 1` such a change passes without anyone saying that they read it, so the merge is where the person decides. | Only commits that the person made themselves (Dec 31, the first version)<br>Claude opens them as the department's App (needs that App's key in every Claude session) |
| <a name="d88"></a>D88 | [R67](requirements.md#r67) | Show progress as one ordinary message that VD edits, made by code from the manager's plan and the agents' records (Dec 31). | The manager keeps those steps anyway, and the records are right also when the manager is not awake. No model writes it, so it costs nothing. An edit notifies nobody. | Only Slack's agent mode with its task cards (they end after 10 minutes, and some of it needs a paid plan. VD uses the mode on top, for what Slack shows by itself)<br>The manager posts updates (each one costs a turn and a notification) |
| <a name="d89"></a>D89 | [R68](requirements.md#r68) | Stop a request in the records, and let each machine cut off its own agent (Dec 31). | It works for every channel, also when the manager is in the middle of something or its machine is gone. | Tell the manager to stop (it takes a turn, and the workers go on meanwhile)<br>Only the Stop button of Slack's agent mode (it just tells the app that it was pressed, so VD needs all of this anyway. It works too) |
| <a name="d90"></a>D90 | [R69](requirements.md#r69) | Ask for short messages in the prompt, and let code send one back once when it is long or holds ids (Dec 31). | A prompt alone is forgotten in a long session. The check costs nothing when the message is fine, and cannot block one for good. | A second model that rewrites messages (cost, and it can change the meaning)<br>Cut long messages off (loses what matters) |
| <a name="d91"></a>D91 | [R70](requirements.md#r70) | Keep attached files in Postgres and copy them into the workspaces (Dec 31). | Agents run on any machine, and Postgres is what all of them reach. The agents need no Slack token, and Claude opens images and PDFs from disk. | A cloud bucket (one more thing to set up)<br>Agents fetch files with Slack's token (they would get to read everything the app can) |
| <a name="d92"></a>D92 | [R31](requirements.md#r31), [R67](requirements.md#r67), [R69](requirements.md#r69), [R70](requirements.md#r70) | Look up what the Slack app may do when `vd slack` starts, and leave out what needs a newer app (Dec 31). | Updating VD should not break a Slack app that a person has to update by hand. | Refuse to start until the app is updated (rejected) |
| <a name="d93"></a>D93 | [R40](requirements.md#r40), [R51](requirements.md#r51) | VD waits for its reviewer in every repo of the accounts under `pull_reviews`, and knows the reviewer's checks by its App's ID (Dec 31). After two hours without a pass or any news, or a day while the Claude plan is at its limit, the person merges. | A check's name can be copied by a job of the repo, its App cannot. When the reviewer is down or was not given a repo, nothing is merged without it, and no pull request waits for it forever. | Wait only for checks that GitHub shows (VD could merge before the first one)<br>A list of reviewed repos in project.yaml (a second place to keep in step with GitHub) |
| <a name="d94"></a>D94 | [R71](requirements.md#r71) | Let an agent attach files from its workspace to a message, and save them with the message in Postgres (Dec 31). | `vd slack` runs on another machine than the agent, whose workspace is gone soon after. The files survive a restart like the message does. Agents need no Slack token. | Agents upload with Slack's own tools (each would need the token)<br>Links to files in the repo (a screenshot does not belong in the code) |
| <a name="d95"></a>D95 | [R72](requirements.md#r72) | Answer "status" with code, from the records (Dec 31). | It is right at once, also while every agent is busy or the plan's limit is reached, and it costs nothing. Only a message that says just that counts, so a request that contains the word goes to the manager. | Ask the manager (a turn that costs money, and it knows only its own request)<br>A Slack slash command (it does not work in threads) |
| <a name="d96"></a>D96 | [R73](requirements.md#r73) | Pass a change on as a new message with the old and the new text (Dec 31). | An agent may have acted on the old text already, so it has to know both. | Replace the text in the records (an agent that has read it would never know)<br>Start over with the new text (loses work over a typo) |
| <a name="d97"></a>D97 | [R74](requirements.md#r74), [R75](requirements.md#r75), [R76](requirements.md#r76), [R77](requirements.md#r77) | `vd slack` recognizes these commands by itself, and only when a whole sentence or the whole message is one (Dec 31). | They work at once, also when the agent is stuck or the plan's limit is reached, and cost nothing. Anything else goes to an agent, so a request that mentions a model is not taken for a command. | Let the manager decide (a stuck one cannot, and a turn costs money)<br>Slack slash commands (they do not work in threads) |
| <a name="d98"></a>D98 | [R74](requirements.md#r74) | Keep the model with the request, and let it count for the next run of each of its agents (Dec 31). | One sentence covers the whole team. Claude Code can go on with a session in another model, so no memory is lost. A review keeps its model, so a cheaper one for the work does not weaken the check. | Change it in the middle of a run (the run would have to start over)<br>A setting for each agent in the thread (people do not know them) |
| <a name="d99"></a>D99 | [R75](requirements.md#r75) | The managers' machines ask GitHub once a minute, as for VD's own pull requests, and the news goes to Slack without an agent (Dec 31). | `vd slack` has no access to GitHub. Only repos of the project are followed, because the same login may see others. | GitHub webhooks (need a public address)<br>Wake an agent for each piece of news (costs money, and there is nothing to decide) |
| <a name="d100"></a>D100 | [R76](requirements.md#r76) | `!restart` stops the request and starts a new one in the same thread (Dec 31). | It uses what Stop does already, and nothing of the old agents can mix with the new ones. The records keep both. | Clear the manager's session and keep the request (its plan, workers and branches would still steer it) |
| <a name="d101"></a>D101 | [R78](requirements.md#r78) | An agent writes the hello, as work that started by itself (Dec 31). | Suggestions that fit need the channel and the repos. As such work it waits at the daily limit, and its id holds the channel, so it happens once. | A fixed text (says nothing about this channel) |
| <a name="d102"></a>D102 | [R79](requirements.md#r79) | One short question to a small model (Sonnet, low effort, no tools) sorts all new messages of a channel together, a few seconds after the last one (Dec 31). | It sees the channel's threads, what they wait for and the talk before, so "the blue one" finds its question, and a request in three messages stays one. It costs about a cent. | An agent that stays in each channel (reads the same, costs more and can be stuck)<br>Rules in code (they cannot tell talk from a request)<br>The manager itself (a full run for each "thanks") |
| <a name="d103"></a>D103 | [R79](requirements.md#r79) | The decision only chooses a place. It never stops work, writes an answer or reaches another channel, and each wrong one can be undone with a tap (Dec 31). | A model can be wrong, and a message can try to steer it. | Let it act and answer too |
| <a name="d104"></a>D104 | [R79](requirements.md#r79) | It is turned on by a message in the channel, and kept in the records (Dec 31). | No file to edit and nothing to restart, and the people in the channel see that VD reads along. | A list of channels in project.yaml |
| <a name="d105"></a>D105 | [R80](requirements.md#r80) | `people` in project.yaml lists Slack member ids (Dec 31). | Who may spend money is decided where the other limits are, and not by someone in the chat. | By role in Slack (an app cannot rely on it)<br>A list for each channel (no one needs it yet) |
