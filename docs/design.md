# How the virtual department works

One AI assistant works on one thing at a time, and its context fills up as the work grows. A
virtual department spreads a software project across many agents instead. Always-on **managers**
own pieces of a request and see them through. Short-lived **workers** pick up tasks, change code
and report back. One **reviewer** reads every pull request. The agents send small messages over a
message bus (NATS) and share the actual work through git. This document explains how the pieces
fit and what happens when something fails. What the system must do is in
[Requirements](requirements.md); R-numbers below point there.

In short:

- **Managers own work, and any copy can take it over.** A manager holds each piece of work with a
  30-second lease that it renews every 10 seconds. If a copy dies, another copy takes the work
  within about a minute and resumes the same conversation.
- **Messages go over the bus; the work goes through git.** Code lives on one team branch per piece
  of work, such as `req-42/payments`, and plans live in a separate context repo. There is no
  shared disk: every task starts from a fresh clone.
- **Nothing merges on someone's word.** A manager can merge or finish only when its success
  criteria pass: commands that must succeed and reviews that must be ticked. On GitHub, every
  change also goes through the reviewer, which decides whether 0, 1 or 2 people must approve.
- **Every run has limits, but the whole has not been measured yet.** Each model run is capped at
  $5 and 30 minutes, with 3 retries after 5, 10 and 20 seconds. The department eval has not had a
  real run, and only one of its tasks is complete.

## 1. A department is a folder of agents on a shared bus

**Each agent is a folder, and the department is a folder of folders.** An agent's folder holds
`soul.md`, a short header (name, purpose, what it accepts, kind, model, limits) followed by its
persona, and `agents.md`, how it works. One `project.yaml` lists the repos, the agents, and
optional routes, relationships, limits, channels and review settings. `vd validate` checks it all
and compiles a read-only registry that every agent reads to learn who else is in the department
(R25 to R28).

**There are three kinds of agent.** A **manager** is always on: it owns a piece of a request,
plans it, hands out work and merges the result. A **worker**, the default kind, starts for a task
and stops after, so workers can scale to zero. The **reviewer** is always on and reviews pull
requests. A department needs at least one manager and may have one reviewer. Agents run on
`claude-opus-5-5` unless their header names another model.

**Anything that must outlive a copy lives outside the agents.** A *copy* is one running instance of
an agent; a role can have several. NATS holds the queues, mailboxes, leases, job records and saved
model sessions. Git holds the code and the plans. GitHub holds pull requests and their statuses.

```mermaid
flowchart LR
    person(["Person<br/>vd ask, vd reply, vd status"])
    subgraph dept["The department"]
        mgr["Managers<br/>always on"]
        wrk["Workers<br/>0 or more copies"]
        rev["Reviewer<br/>one copy"]
    end
    subgraph nats["NATS"]
        queues["Role queues and<br/>job mailboxes"]
        state["Leases and<br/>job records"]
        sessions["Saved sessions"]
        outbox["Human outbox<br/>and events"]
    end
    subgraph gitHost["Git host"]
        code["Code repos<br/>team branches"]
        context["Context repo<br/>plans"]
    end
    github[("GitHub<br/>pull requests, statuses")]

    person --> queues
    outbox --> person
    dept <--> queues
    dept --> state
    dept --> sessions
    dept --> outbox
    dept <--> code
    mgr <--> context
    rev <--> github
```

**Figure 1:** The pieces of a department and where their state lives. A copy can die at any time
without losing anything.

**NATS keeps each kind of data only as long as needed.** Queues and mailboxes drop a message once
an agent acknowledges it. The human outbox keeps messages for 30 days and the events stream for 7.
Leases expire after 30 seconds. Job records are never deleted, only marked closed.

## 2. A request travels down a tree of jobs and back up

**Everything hangs on the job.** A *job* is one agent's part of one request, named
`request/scope/agent`, for example `req-42/main/manager`. A *scope* is the piece of the request one
manager owns; the first is always `main`. Each job has a *mailbox*, a private queue read only by
the copy that holds the job. The mailbox, the lease and the session id all derive from the job's
name, so any copy can find them after a restart.

```mermaid
sequenceDiagram
    actor P as Person
    participant RQ as Manager request queue
    participant M as Manager job req-42/main
    participant WQ as Worker queue
    participant W as Worker
    participant H as Human outbox
    P->>RQ: vd ask (new request)
    RQ->>M: a manager copy takes the job and its lease
    M->>M: writes the plan and its success criteria
    M->>WQ: assign_task, with reply_to set to its job
    WQ->>W: one free worker copy pulls the task
    W->>W: clones, works on the team branch, pushes
    W->>M: done, into the job's mailbox
    M->>M: check_criteria, then merge
    M->>H: done, to the person
    H->>P: vd ask prints the result
```

**Figure 2:** A request from start to finish, with one manager and one worker. Larger requests
repeat the middle at each level of the tree.

**Results find their way back through `reply_to`.** Every task carries `reply_to`, the job address
of its sender, and the done or blocked report goes to that mailbox (R2). The entry manager has no
parent, so it reports to the human outbox, and `vd ask` stops when it sees that final report.

**Routes can pass a result on, but the manager still hears about it.** A route in `project.yaml`,
such as `from: worker, on: done, to: tester`, sends a result to another role, decided by
configuration, never by a model (R21). The next role gets it as a new task that still replies to
the original manager, and the manager gets a note. Managers do not use routes. Who may message whom
is open by default; an optional `relationships` list narrows it (R24).

**Any agent can ask the person a question.** `message_human` puts the question in the human outbox
with the asker's job address, and `vd reply <job> "text"` drops the answer into that job's mailbox.
For a manager the answer starts a new turn. The caveat: a worker reads its mailbox only while
waiting inside `send_message`, and the reader is deleted after each task, so a person's answer to a
worker's question has no reader today.

## 3. Managers hold jobs with leases, so any copy can take over

**A manager copy runs many jobs, but each job has exactly one owner.** For each new request or
scope, a manager copy writes a job record, moves the message into the job's mailbox, and tries to
take the job's *lease*: a short claim stored in NATS that lasts 30 seconds, is renewed every 10, and
cannot be taken by anyone else while live.

**The model runs only when mail arrives.** Each mailbox message is one *turn*, one run of the
model. Before a turn, the manager pulls the latest plan and resets its clones to the team branch,
so it sees what workers pushed. During the turn, a heartbeat tells NATS every 10 seconds that the
message is still in progress; otherwise NATS would hand it out again after 60 seconds. After the
turn, even a failed one, the manager pushes its plan and its own code changes. An idle manager
costs one connection and no model calls.

```mermaid
stateDiagram-v2
    [*] --> Open: request or scope arrives, job record written
    Open --> Held: a copy takes the lease
    Held --> Turn: a message arrives in the mailbox
    Turn --> Held: turn ends with a report, a blocked report or a failure
    Held --> Open: copy dies or loses the lease, which expires after 30 s
    Turn --> Closed: finish(done), with criteria met
    Closed --> [*]
```

**Figure 3:** The life of a manager job. Only `finish(done)` closes it; everything else returns it
to waiting for the next message.

**Closing a job is deliberate.** `finish(done)` works only when `check_criteria` passes.
`finish(blocked)`, and a turn that fails after its retries, report "blocked" to the parent but
leave the job open for the next message, such as an answer. The report is sent before the job is
marked closed, so a crash in between repeats the report rather than losing it.

**A dead copy's jobs are picked up within about a minute.** Every 10 seconds each manager copy
sweeps the job records and takes any open job of its role whose lease has expired. The new owner
clones fresh, reads the plan, and resumes the same model session, because the session id comes from
the job's name (R32). A lease is checked only between messages, so a turn already running is not
stopped.

```mermaid
sequenceDiagram
    participant A as Manager copy A
    participant L as Lease store
    participant B as Manager copy B
    participant MB as Job mailbox
    A->>L: takes the lease, 30 s
    loop every 10 s
        A->>L: renews it
    end
    Note over A: copy A crashes
    Note over L: lease expires within 30 s
    B->>L: next sweep, at most 10 s later, takes the lease
    B->>B: fresh clone, reads the plan
    MB-->>B: unfinished message returns after 60 s
    B->>B: turn runs, resuming the same session
```

**Figure 4:** Takeover after a crash. A test checks this with shortened timings: copy A hangs, and
copy B takes the job and resumes the session.

## 4. A worker runs one task at a time, in a fresh clone

**A worker copy pulls one task, does it, and pulls the next.** Pulling is atomic, so two copies
never get the same task (R20). A manager can name a label, such as `worker.checkout`; tasks with the
same label share a job, so they run in order and the worker remembers the earlier ones. If another
copy holds that job's lease, the task goes back on the queue for 5 seconds.

**Every task starts from a fresh clone.** The worker clones the repos its header lists, the repos
the task names and the shared library, on the team branch, plus the context repo to read the plan.
A repo's pre-commit hooks are installed when it has them, so every commit runs its checks (R15).
The workspace is deleted when the task ends.

```mermaid
flowchart TD
    pull["Pull one task from the role queue"] --> lease{"Job lease free?"}
    lease -- no --> later["Back on the queue, retry in 5 s"]
    lease -- yes --> clone["Fresh clone on the team branch<br/>resume the session if one exists"]
    clone --> run["Run the model<br/>heartbeat every 10 s<br/>$5 cap, 30 min limit"]
    run --> ok{"Run succeeded?"}
    ok -- yes --> push["Commit and push leftover work<br/>push context repo changes"]
    push --> deliver["Send done or blocked<br/>to reply_to, or along a route"]
    ok -- no --> retry{"Retries left, and<br/>not a budget error?"}
    retry -- yes --> backoff["Back on the queue<br/>after 5, 10 or 20 s"]
    retry -- no --> blocked["Send blocked: what was tried,<br/>what failed, a next step"]
    deliver --> cleanup["Acknowledge, release the lease,<br/>delete the workspace"]
    blocked --> cleanup
```

**Figure 5:** How a worker handles one task, including the retry branch.

**The model runs with fixed tools and limits.** The runner uses the Claude Agent SDK with file,
search and shell tools; web search and fetch are off unless the header says `web: true`. Workers
also get `list_agents`, `describe_agent`, `send_message`, `message_human` and `finish_task`. The
agent never stops to ask permission, and no user settings are loaded. Each run is capped at $5 and
30 minutes, both set per agent.

**Work is not lost at the end of a task.** After a successful run, the runner commits anything left
uncommitted and pushes it. If hooks still fail after two tries, it commits without them rather than
lose the work. If a push is rejected because someone pushed first, it rebases once and pushes
again: whoever finishes second rebases (R23).

**Failures are retried, then reported up.** A failed run is retried 3 times, after 5, 10 and 20
seconds. A timeout is retried; a budget error is not, because a retry would hit the same cap. After
the last attempt the worker sends "blocked" with what was tried, what failed and a next step, and
nothing is pushed (R35).

## 5. Agents share work through git, one team branch per scope

**Each scope gets one team branch.** It is named `<request>/<scope>`, such as `req-42/payments`,
and starts from the parent scope's branch or the repo's default branch. Workers commit straight to
it, and the manager may commit small changes too. Every agent is told never to force-push or push to
the default branch, which changes only through a manager's merge.

**Managers split large work into sub-scopes.** `delegate_scope` sends a scope to the manager role,
and any free manager copy takes it as a new job one level down. By default a request goes at most 3
levels deep, and each manager has at most 10 direct reports (R3). A sub-scope merges into its
parent's branch, or, with `own_pull_request`, straight into the default branch, for a piece that
can ship alone.

```mermaid
flowchart TD
    person(["Person"]) --> m0["Entry manager<br/>job req-42/main/manager<br/>branch req-42/main, depth 0"]
    m0 -->|assign_task| w1["worker.api<br/>commits to req-42/main"]
    m0 -->|delegate_scope| m1["Manager copy<br/>job req-42/payments/manager<br/>branch req-42/payments, depth 1"]
    m1 -->|assign_task| w2["worker<br/>commits to req-42/payments"]
    m1 -.->|"merge when its criteria pass"| m0
    m0 -.->|"pull request, review, merge"| main[("main")]
```

**Figure 6:** The tree of scopes and branches for one request. Each manager merges into its
parent's branch; the entry manager merges into main.

**The plan is the tracker, kept in the context repo.** The *context repo* is a separate git repo
for plans and specs. Each scope's plan is `context/<request>/<scope>/plan.md`, with the ask, the
team, a table of steps and a success-criteria list. Only the owning manager writes it, and it is
pushed after every turn (R12, R14). A new owner uses it to pick up where the last one stopped.

**"Done" is decided by evidence, not by a report.** The success criteria are a checklist:

```
- [ ] run backend: pytest -q
- [ ] review: a worker who did not write the change reads the diff
```

A `run` item is a command that must pass within 30 minutes. A `review` item passes only when the
manager ticks it. `check_criteria` brings the team branch up to date, runs the commands, then
resets the clones so files the checks create are never pushed. `merge`, `finish(done)` and
`open_pull_request` refuse unless the criteria pass (R33).

**Merging is a manager tool.** Outside the reviewer's repos, and for a sub-scope merging into its
parent, `merge` makes a merge commit of the team branch into its base and pushes it. A conflict
aborts the merge and asks the manager to rebase. If a protected branch rejects the push, `merge`
opens and merges a pull request with `gh` instead.

## 6. The reviewer reads every pull request before it merges

**Every change to a GitHub repo's main branch goes through a pull request.** The reviewer covers
every GitHub repo in the project except the context repo; other repos merge directly. This section
is an overview; the full design is in [How the reviewer works](reviewer/design.md).

**A manager can open a pull request only with evidence.** `open_pull_request` refuses unless the
criteria pass and the plan has both a `run` criterion for that repo and a `review` criterion. The
pull request says why, how it was tested, the risk, and how to revert. The reviewer also polls
GitHub every 60 seconds, so pull requests that people open are reviewed too.

```mermaid
sequenceDiagram
    participant M as Manager
    participant GH as GitHub
    participant R as Reviewer
    participant P as Person
    M->>GH: open_pull_request, only if criteria pass
    M->>R: review task
    R->>GH: findings, risk tier, statuses
    R->>M: cannot merge yet, with the reasons
    M->>GH: pushes fixes, or close_finding with a reason
    M->>R: open_pull_request again
    R->>M: reviewed and approved
    P->>GH: approves, only when the risk needs a person
    M->>GH: merge, re-tested on the latest main
```

**Figure 7:** The loop between a manager and the reviewer for one pull request.

**A review is many small model calls that vote.** Four finders each ask one question: does the
change solve its problem, fit the system, break something else, or open a security hole. Then 3
voters (5 at the deep setting) judge each finding, and it stays only if most call it real. Another
call picks a risk tier: Low needs 0 people, Medium 1, High 2. The reviewer never approves anything;
only people approve, on GitHub (R40).

**Nothing merges while anything blocks.** A change can merge only when its newest commit is
reviewed, no review thread is open, nobody requested changes, enough people approved, and no other
check is failing or running. The `merge` tool then takes a per-repo merge lease, merges onto the
latest main locally, re-runs the plan's commands, and merges on GitHub only if main has not moved,
up to 3 tries.

**The reviewer has its own limits.** It runs as one copy, at most 3 reviews at a time, with $15 per
review in the starter department. A failed review is retried after 1, 5 and 30 minutes. From the
third round it judges only the new part of a change and tells the author to reconsider the
approach.

## 7. One folder is built into images and run on Kubernetes

**Locally, the department runs in one process.** `vd dev-server` starts NATS, `vd run` starts every
agent, and `vd ask` sends a request. The cluster runs the same code; only where it runs changes.

**Shared skills and MCP servers come from the commons.** The *commons* is one git repo of plugins
in the open Agent Plugins format (R10). `vd commons check` fails in CI if generated files drift, an
MCP server is not pinned to an exact version, or something looks like a secret. A local run
fetches the commons each task; an image carries it baked in at one commit, so a deployed agent
never fetches it.

**Each agent becomes one image.** A shared base image adds git, `gh` and the library to
`python:3.12-slim`. Each agent's image adds the department folder and its plugins, plus its own
Dockerfile if it needs extra tools (R17). The tag combines the department's commit, the library
version and the commons commit, so a change to any of them gives a new tag.

```mermaid
flowchart LR
    folder["Department folder<br/>project.yaml, agents, skills"] --> validate["vd validate<br/>and the registry"]
    commons["Commons<br/>at one commit"] --> build
    validate --> build["vd build<br/>base image and one image per agent"]
    build --> push["vd push<br/>with the user's Docker login"]
    validate --> chart["vd generate<br/>Helm chart"]
    push --> deploy["vd deploy<br/>preflight, then helm upgrade"]
    chart --> deploy
    deploy --> cluster
    subgraph cluster["Kubernetes cluster"]
        setup["Setup job<br/>creates streams and queues"]
        natsPod[("NATS<br/>1 replica, 5Gi disk")]
        mgrPod["Manager, 1 copy"]
        revPod["Reviewer, 1 copy"]
        wrkPod["Worker, 0 to 3 copies"]
        keda["KEDA"]
        keda -->|"reads the queue backlog"| natsPod
        keda -->|"scales"| wrkPod
    end
```

**Figure 8:** From department folder to running cluster. `vd ship` runs build, push and deploy at
one version.

**Kubernetes runs it with Helm and KEDA.** `vd generate` writes a Helm chart with one deployment
per agent and an in-cluster NATS (R16, R18). A setup job creates the queues after each install or upgrade, so
KEDA can watch them before any agent starts. KEDA scales workers from 0 to 3 copies as tasks wait;
managers and the reviewer stay at 1. Pods get 30 minutes to stop, the task timeout, so scaling down
does not cut a task short. `vd deploy` stops if KEDA is missing.

**Secrets stay out of images.** Agents read one shared Kubernetes secret plus an optional
per-agent one, so the reviewer can have its own GitHub token. Terraform samples for GCP and AWS
create the cluster, registry and KEDA; they are not part of the library (R19), and the cluster fee
alone is about $73 a month on either cloud.

## 8. When things fail, the lowest capable level handles it

**Most failures are retried where they happen; the rest go up one level.** The retry count is
NATS's delivery count, so a crash mid-task also uses up an attempt. A manager's failed turn follows
the worker's rules but leaves the job open.

| What fails | What happens |
| --- | --- |
| A model run errors or times out | Retried 3 times after 5, 10 and 20 s, then reported as blocked |
| A run hits its budget | Not retried; blocked, suggesting a bigger budget or a smaller task |
| A worker copy crashes | The task returns after 60 s; the job lease frees after 30 s |
| A manager copy dies | Another copy takes the job on its next sweep and resumes the session |
| A push is rejected | Rebase once and push again; a failure is noted in the result |
| Pre-commit hooks keep failing | Two tries, then commit without the hooks |
| A merge conflicts | Aborted; the manager is asked to rebase |
| Main moves during a reviewed merge | Re-test on the new main, up to 3 tries, then try later |
| A review fails | Retried after 1, 5 and 30 minutes, then an error status |
| NATS is not up yet | In the cluster, wait up to 300 s, backing off from 1 s to 10 s |

**What cannot be retried becomes a manager's decision.** A blocked report arrives as a new turn
with the failure details. The manager retries with feedback, reassigns, splits the work again, or
asks the person, who is involved only for decisions or when limits are hit (R35).

## 9. How you know it works: events, status and evals

**Every runner reports what it does as events.** Each start, finish, block, failure and manager
turn becomes an event with the job, the agent and the cost. `vd status` replays them and prints
each job's state, task counts, cost and last summary, with estimated totals by request and by agent.
A web dashboard is planned for later (R36).

**Tests run the whole department with scripted agents.** The suite runs the real runners, tools and
git, against an in-memory bus and a real NATS server, with scripts in place of the model. It covers,
for example, takeover after a hang, 4 attempts for a failing task, and a budget error tried once.

**The department eval checks what ends up on main.** Built on Inspect AI, each trial runs in a fresh
Docker sandbox, sends a request, and lets a model play the person. Graders then check main: did it
move, how did the request end, do linters and hidden tests pass. Each task runs 3 trials of up to
30 minutes; what counts is whether all of them pass.

**The reviewer eval replays past mistakes.** It reviews 7 past changes from this repo, 5 with a
known bug and 2 clean, and measures bugs caught, false alarms, too few people asked, and cost.

**Neither eval has proven much yet.** The department eval has only run against a mock model, and
only one of its four tasks, `add-json-flag`, is complete. It never exercises the reviewer, because
its repos are not on GitHub. Only 1 of the 7 reviewer cases is confirmed, and there is no saved
baseline yet.

## 10. Not built yet

**A consistent architecture (R38) is specified, not built.** Design decisions and the person's
corrections are to carry over to every later session, and every change is to fit the project's
architecture, from infrastructure down to functions. One written standard of good code covers every
project, and agents cannot change it. A separate architect agent is the only one that can write a
project's architecture record, and it never runs twice at once. Managers call it only when the
record has a gap, and each change is checked against the architecture before it merges. Still open:
what the standard says, the shape of the record, how the system refuses record changes from other
agents when all share one GitHub token, and how the checks in the code repos are protected.

**A recurring cleanup job (R39) is open.** It is to look at the whole codebase, remove duplicated
code and code marked for removal, and report when the written architecture no longer matches the
code. It works without asking, its changes are reviewed like any other, and it never goes against
the person's corrections. How often it runs, and what starts it, is not decided.

**The Slack channel comes next.** `project.yaml` already accepts channels, and the starter
department names a Slack channel (R31), but no adapter exists yet. People use `vd ask`, `vd reply`
and `vd status`.

**Some planned backends and protections are missing.** NATS is the only bus, though R11 allows
others such as GCP Pub/Sub. Sessions are saved only in NATS; the Terraform samples create cloud
buckets for them that the library does not use yet (R32). Agents share one GitHub token, apart from
the reviewer's optional own, while R7 asks for one identity per agent.

**How well the department does real work is still unknown.** Every mechanism above is covered by
tests with scripted agents, but no real request has been run through the department eval, and the
reviewer eval rests on one confirmed case. Those runs, more than this design, will show whether it
holds up.

## Where it lives

| Folder under `src/vdept/` | What it does |
| --- | --- |
| `cli.py` | The `vd` command |
| `department/` | Loads and validates a department, its routes and relationships; compiles the registry |
| `messages/` | The message format and every derived name: subjects, mailboxes, branches, images |
| `runtime/` | The manager, worker and reviewer runners, their tools, plans and success criteria |
| `backends/` | The bus, leases, job records and session store: NATS, or in memory for tests |
| `harness/` | The model loop: the Claude Agent SDK, or scripted agents for tests |
| `git.py` | Clones, team branches, commits and pushes |
| `github.py` | Pull requests, reviews, statuses and issues, through the `gh` CLI |
| `review/` | One review: finding, voting, risk tiers, rounds, the merge gate and statistics |
| `channels/` | The terminal channel (`vd ask`, `vd reply`) and `vd status` |
| `commons/` | Authoring, checking and fetching the commons |
| `deploy/` | Images, the Helm chart, deploy and ship |
| `templates/` | The starter department and the chart's fixed templates |
