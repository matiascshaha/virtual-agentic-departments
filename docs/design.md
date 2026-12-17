# How the department works

One AI assistant works on one thing at a time, and its context fills up as the work grows. A
team of agents can work on many things at once, each with only its own job in view. But a team
needs what any team needs: someone to plan and split the work, a way to talk, a shared place for
the work itself, and a way to tell when something is really done.

The virtual department gives agents those things. You send a request. A manager plans it, hands
pieces to workers running in parallel, checks the result against criteria it wrote up front, and
merges. You are asked only for decisions. What it must do is in [requirements.md](requirements.md).
This document explains how it does it. The reviewer has its own design: [reviewer/design.md](reviewer/design.md).

## The pieces

A department is a set of agents defined in one folder, running against a message bus and the
project's git repos.

- **Managers** are always on. Each one owns a piece of a request, called a scope, and keeps a
  plan for it. A manager can do small work itself, give tasks to workers, or hand a smaller scope
  to another manager.
- **Workers** come and go. A worker takes one task, does it on a shared team branch, reports back
  and forgets it. Roles like developer or QA are workers, and you can add your own.
- **The reviewer** reviews every pull request, and holds the merge until the review, the checks
  and the people it needs are clear.
- **People** send requests and answer questions, through the terminal today and Slack next.

```mermaid
flowchart LR
    person(["A person"])
    manager["Manager<br/>plans, splits, merges"]
    sub["Manager<br/>a smaller scope"]
    workers["Workers<br/>one task each"]
    reviewer["Reviewer"]
    bus[["NATS<br/>queues, mailboxes,<br/>leases, sessions"]]
    git[("Git<br/>code repos and<br/>the context repo")]

    person -->|"vd ask"| bus
    bus --> manager
    manager -->|"delegate_scope"| sub
    manager & sub -->|"assign_task"| workers
    workers -->|"done or blocked"| manager
    manager -->|"open_pull_request"| reviewer
    manager & sub & workers <-->|"push and pull"| git
```

Two rules shape the rest:

- **The bus carries signals, git carries work.** Messages are short: a task, a result, a
  question. Plans, specs and code live in git, where any agent that joins can read them.
- **Evidence decides done, not a report.** A worker saying "done" doesn't finish anything. A
  scope is done when its manager's success criteria pass: commands that must succeed, and
  reviews that must approve.

## How a request flows

Here is one request from start to finish, with one manager and one worker.

```mermaid
sequenceDiagram
    participant P as Person
    participant M as Manager
    participant C as Context repo
    participant W as Worker
    participant G as Code repo

    P->>M: vd ask "Add a /health endpoint"
    M->>C: write plan.md with success criteria
    M->>W: assign_task (repos, criteria, team branch)
    W->>G: clone fresh, work on the team branch, push
    W-->>M: done, with a summary
    M->>M: check_criteria runs the plan's commands
    M->>G: pull request, review, merge
    M-->>P: done
```

1. `vd ask` puts the request on the manager role's queue. A manager copy takes it.
2. The manager writes its plan to `context/<request>/main/plan.md` in the context repo. The plan
   lists the steps, who owns each, and a `## Success criteria` checklist:
   ```
   - [ ] run backend: pytest -q
   - [ ] review: reviewer approves the API
   ```
3. It gives tasks to workers with `assign_task`, or a scope to another manager with
   `delegate_scope`. Each task names the repos, the criteria and the team branch.
4. Workers do the work and report done or blocked. Each report arrives as a new message for the
   manager, who reads it, updates the plan and decides what's next.
5. When `check_criteria` passes, the manager opens a pull request, answers the reviewer, merges,
   and reports done to whoever gave it the scope: a parent manager, or you.

## Jobs, mailboxes and leases

Many copies of the same role run at once, and any of them can crash. So work isn't tied to a
copy. It's tied to a **job**: one agent's part of one request, named `<request>/<scope>/<agent>`,
for example `req-1a2b/payments/manager`.

Each job has:

- **A mailbox** on the bus. Results, questions and answers for the job go there, so they find
  their way back along any chain, however deep.
- **A lease**, so only one copy works on the job at a time. A copy takes the lease, renews it
  every 10 seconds, and loses it after 30 seconds of silence.
- **A session**, the model's conversation so far, saved in the bus's object store under an id
  derived from the job's name. Whichever copy picks the job up resumes the same conversation.

When a manager copy dies, its leases expire. Every 10 seconds the other copies look for open jobs
nobody holds, and one takes each over. It clones the repos again, reads the plan from git, loads
the session, and carries on reading the mailbox.

```mermaid
stateDiagram-v2
    [*] --> Waiting: request or scope arrives
    Waiting --> Held: a copy takes the lease
    Held --> Held: a message arrives,<br/>one model turn
    Held --> Waiting: the copy dies,<br/>its lease expires
    Held --> Closed: finish(done),<br/>criteria pass
    Closed --> [*]
```

A manager calls the model only when a message reaches one of its job mailboxes. Between messages
it holds leases and waits, so an idle manager costs nothing but a connection.

## A worker's task

A worker pulls one task at a time from its role's queue. The queue gives each task to one copy
only, so copies of a role split the work between them. For each task, the worker:

1. Takes the job's lease, so a retry of the same task can't run twice at once.
2. Clones the repos the task needs, plus the shared library, fresh onto the team branch. There is
   no shared disk. If a repo has a `.pre-commit-config.yaml`, its checks run on every commit.
3. Runs the agent under the role's dollar cap and timeout, resuming the job's session if there is one.
4. Commits and pushes anything left uncommitted, so no work is lost.
5. Sends the result where the route says, then deletes the workspace.

A worker can ask its manager or a person a question in the middle of a task and wait on its own
mailbox for the answer. A manager doesn't wait: the answer comes to its mailbox as a new turn.

## Where results go

By default, a result goes back to the job that assigned the task. `project.yaml` can change that
with **routes**, written as rules: `from: developer, on: done, to: qa` sends a developer's
finished work to QA first. The first matching rule wins. Routes are plain configuration, not a
model's choice, so the same result always goes to the same place. When a result is routed on,
the manager still gets a note, and the next agent reports back to it.

**Relationships** limit who can message whom. Leave them out and any agent can message any agent.
A message to someone outside an agent's list is refused.

Every agent's prompt lists the other agents, what each is for and what it accepts, and the
project's repos. The list is compiled once from the agent folders, so it can't disagree with them.

## Sharing work through git

Agents share work the way a human team does: through branches and pull requests.

- **The team branch.** Each scope gets one branch, such as `req-1a2b/payments`. Every task in the
  scope carries its name. Workers commit to it, each on the files its task covers, and whoever
  pushes second rebases. Before each turn, the manager pulls everyone's pushes.
- **The context repo.** Plans, requirements and specs live in their own git repo, at
  `context/<request>/<scope>/`. Only a scope's manager writes its plan. The plan is the tracker
  and the team page: any agent joining the scope reads it first.
- **The shared library.** Logic that more than one service needs lives in one repo, named in
  `project.yaml`. Every task gets it, and the prompt tells agents to look there before writing code.
- **Merging.** `merge` runs the criteria first and refuses if any fail. In a GitHub repo the
  reviewer covers, it merges the pull request once the review, the approvals and the checks are
  clear. Elsewhere it merges the team branch directly.

## When things go wrong

Failures are handled at the lowest level that can fix them.

| What fails | What happens |
| --- | --- |
| A copy crashes | The bus redelivers its task, or the lease expires and another copy takes the job |
| A task fails | It's retried after 5, 10, then 20 seconds, up to the role's `retries` |
| A task runs too long | The role's `timeout_minutes` stops it, and it's retried |
| A task hits its dollar cap | Not retried, since a retry would hit it again |
| Retries run out | The manager gets the failure: what was tried, what failed, and a suggested next step |
| The manager can't fix it | It reports blocked to its parent, and up the chain only as far as needed |

The manager decides what to do with a failure: retry with feedback, give it to someone else,
split it, or ask. A person hears about it only when a manager can't decide alone.

## One agent, many places

Each agent is a folder: `soul.md` says who it is (name, purpose, kind, model, dollar cap,
timeout, repos, skills), and `agents.md` says how it works. Know-how, such as code review or
testing, isn't a separate agent. It's a skill from the **commons**, a shared repo of skills and
MCP servers, that any agent can load.

The same folder runs the same way everywhere.

```mermaid
flowchart LR
    folder["Department folder<br/>project.yaml, agents/,<br/>skills/"]
    commons[("Commons<br/>skills and MCP servers")]
    validate["vd validate"]
    local["vd run<br/>every agent in one process"]
    build["vd build<br/>one image per agent"]
    chart["vd generate<br/>one Helm chart"]
    cluster["Kubernetes<br/>KEDA scales each role<br/>on its queue"]

    folder --> validate
    validate --> local
    validate --> build --> chart --> cluster
    commons -->|"fetched at task start"| local
    commons -->|"baked in at one commit"| build
```

**On your machine**, `vd run` starts every agent in one process against a local NATS server, and
fetches the commons when a task starts.

**In a cluster**, `vd build` makes one image per agent: the library's base image plus the
department, with the commons baked in at one commit. `vd generate` writes a Helm chart with a
deployment per agent, NATS, and a KEDA rule for each role that scales it on its queue. Managers
keep one copy always on. Workers scale to zero when idle and get copies when tasks wait. Agents
never fetch the commons in the cluster, so every run uses the commit its image was built with.

Every agent needs two secrets: `ANTHROPIC_API_KEY` and `GH_TOKEN`. The README covers where to keep them.

## Watching it

Each agent publishes an event when a task starts, finishes, gets blocked or fails, and after
each manager turn, with what it cost. `vd status` shows them. Events are kept for 7 days.
Questions for people and final answers go to a separate outbox, which `vd ask` and `vd reply`
read and write.

## Not built yet

**Keeping the architecture consistent (R38).** Agents copy the code around them, and a decision
made in one session is gone in the next. The plan has two layers:

- **The standard:** what good code means, written once in the commons, the same for every project.
  Only the person changes it.
- **The record:** one project's decisions and the person's corrections, in `architecture/` in the
  context repo. Only the **architect** writes it: an agent that runs at most one copy, so
  decisions are made one at a time.

When a manager's plan needs a decision the record doesn't have, it asks the architect, which
decides, writes the decision with its reasons, and replies with the rules for this change. The
manager puts those rules in the worker's task. Before merging, a fresh reviewer checks the change
against the standard and the record. The person's corrections are final. Each decision says what
happens to older code: it's updated in the same change, or labelled "don't copy" for removal.
Rules a machine can check become automatic checks in the code repos.

Still open: what the standard says, the exact shape of the record, and how to stop agents other
than the architect from changing it, since all agents share one GitHub token today.

**Cleaning up (R39).** A recurring job looks at the whole codebase, since a review sees only one
change. It removes duplicated code and code labelled "don't copy", and tells the architect when
the record and the code disagree. Its changes are reviewed like any other. What starts it is open.

**Slack.** The terminal is the only channel today. Slack comes next, as an adapter that turns a
channel message into a request for the entry manager and sends replies back.

## Where it lives

| Where | What |
| --- | --- |
| `src/vdept/department/` | Loading and checking a department, routes, relationships, the agent list |
| `src/vdept/messages/` | The message shape, and every name derived from the project's name |
| `src/vdept/runtime/manager.py` | Manager jobs: intake, leases, takeover, one turn per message |
| `src/vdept/runtime/worker.py` | Worker tasks: clone, run, push, route, retry |
| `src/vdept/runtime/tools.py`, `plan.py`, `criteria.py` | The agents' tools, the plan file, checking criteria |
| `src/vdept/backends/` | NATS (queues, mailboxes, leases, jobs, sessions), or memory for tests |
| `src/vdept/harness/` | The agent loop: the Claude Agent SDK, or scripted agents for tests |
| `src/vdept/git.py` | Cloning, team branches, pushing |
| `src/vdept/channels/` | The terminal channel and `vd status` |
| `src/vdept/deploy/` | Images, the Helm chart, deploy and ship |
| `src/vdept/commons/` | Authoring the commons, and fetching it |
