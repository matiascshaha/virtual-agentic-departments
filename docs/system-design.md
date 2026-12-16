# Virtual Department: System Design (draft)

> This file is the source of truth: change the docs here, through pull requests. The [Claude Doc](https://claude.ai/artifact/VDeb2BLHcSnNPkg1BgNnD8) it started from is no longer updated. See also [Requirements](requirements.md), [System design](system-design.md) and [Architecture diagrams](architecture-diagrams.md).

Dec 6, 2026 · @Matias Perichon

Architecture diagrams: [Virtual Department: Architecture Diagrams (provisional)](architecture-diagrams.md)

Requirements: [Virtual Department: Requirements](requirements.md)

This explains each part of the system component diagram (section 1 of the diagrams Doc), in the same order. It covers only what has been decided or drawn so far. Anything undecided is marked **OPEN**.

## Tech stack

The library is written in Python, runs agents with the Claude Agent SDK and uses NATS JetStream as the first bus backend (decided 2026-12-09).

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.12+, asyncio | First-class Claude Agent SDK; good NATS and Kubernetes libraries |
| Tooling | uv, ruff, pytest | Fast installs, one lockfile, simple tests |
| CLI | Typer | One command per row of the Commands table |
| Config and message schemas | Pydantic v2 | Checks project.yaml, the soul.md header and the message envelope; the core of validate (R26) |
| Bus, scope leases, session store | NATS JetStream (nats-py) | Streams for tasks, KV with expiry for leases, object store for sessions: one dependency |
| Agent harness | Claude Agent SDK (claude-agent-sdk) | Built-in file, shell and git tools, MCP and skills; built-in agent tools run as in-process tools |
| Default model | claude-opus-5-5 | Set per agent (R4); claude-sonnet-5-5 and claude-haiku-5-5 are cheaper options |
| Git | git CLI in the runner; gh CLI for PRs | Agents already know these tools |
| Helm chart output | Fixed Helm 3 templates shipped with the library, plus a values.yaml generated per department; KEDA NATS JetStream scaler | Scales each role on its queue depth (R18). No Jinja2: the templates range over the generated values, so nothing is rendered twice |
| Slack adapter | Slack Bolt, Socket Mode | No public URL needed, works on kind |
| Local development | `vd dev-server` (NATS from the nats-server-bin package, no Docker needed), or NATS in Docker | Phase 1 runs without Kubernetes |

Sessions: the runner uploads the Agent SDK session file to the NATS object store under request/scope/agent and resumes it on the next task for that job. Budget: each task runs with a hard dollar cap (max\_budget\_usd), and each runner reports the task's cost on the events topic. Costs are client-side estimates.

## People

**What it does:** People make requests and answer questions through a channel. Each channel points at a manager, its entry point; only managers are channel entry points (R31). A department can have several managers, so there is no single front door, and any agent can reply to a person. For example, a person asks the support manager, the support manager asks a worker to run diagnostics, the worker replies to the support manager, and the support manager replies to the person. Any agent can talk to any agent or person by default. Optional relationships in project.yaml can limit this (R24).

**In and out:** People send requests and answers through a channel adapter. Updates, questions and results come back through the same channel.

**Open questions:**

- **OPEN:** How does a person reach a specific agent through a channel?

## Channel adapters (Slack, Jira, others)

**What it does:** Each adapter connects one outside channel to the bus. Adding a new channel means writing one adapter, without touching the core.

**Adapter contract:** every adapter does the same job. A channel message becomes a bus task for the target manager, and replies go back to the channel. Slack comes first, and other channels are added one at a time. Each adapter is configured in project.yaml: the adapter, its target manager, and credentials from a Kubernetes secret.

**In and out:**

- A new request from a person is published to `requests.new`.
- The adapter listens on `humans.outbox` and posts agents' messages to the channel, such as through the Slack API.
- A person's reply is published to the inbox of the agent that asked, with its request id, so that agent knows which task it belongs to.

**Open questions:**

- **OPEN:** Should Slack use one channel per department?

## Pub/sub bus (fixed core)

**What it does:** This is the one transport that every part uses to talk. It carries only small messages and signals. The actual work lives in the shared workspace.

**In and out:**

- `requests.new` carries new requests from the adapters.
- `manager.inbox` carries results, blocked questions and replies to a manager.
- `agent.<name>.tasks` carries task assignments to each agent.
- `humans.outbox` carries messages from any agent to people.

The core lets any agent message any other agent or a human over the bus. Any agent can talk to any agent by default. Optional relationships in project.yaml can limit this (R24).

**Relationships:** each entry lists who one agent may message, with `human` for people. An agent with no entry may message anyone.

**Addressing:** every job (request, scope and agent) has its own mailbox, and every task carries reply\_to naming the sender's job mailbox. Done, blocked and replies go to that mailbox, so they reach the right parent and find their way back along any chain. The copy that holds the job's lease reads its mailbox; a manager's inbox is the mailbox of the scope it holds.

## Pub/sub design

**Three ideas**

- **Topic:** a named mailbox. Anyone can drop a message into it.
- **Subscription:** a reader attached to a topic. Each subscription gets its own copy of every message. Several workers sharing one subscription split the messages between them.
- **Message:** a small JSON envelope with a few standard fields.

**Topics**

| Topic | Who publishes | Who subscribes |
| --- | --- | --- |
| `requests.new` | Slack and Jira adapters | The manager the channel names (R31) |
| `agent.<role>.tasks` (one per role) | Any manager, or any agent its agents.md allows | That role's agent copies |
| `manager.inbox` | Agents (to their own manager), and adapters (human replies) | Manager |
| `humans.outbox` | Any agent | Slack and Jira adapters |
| `events` | Every runner | The status command (later, the web dashboard) |

**Subscriptions**

- All copies of one role share a single subscription. For example, every worker copy shares one subscription on `agent.worker.tasks`, so each task goes to exactly one of them. That is how the system runs work in parallel.
- Each adapter has its own subscription on `humans.outbox`. So the Slack and Jira adapters both see every message, and each decides whether it's theirs.

**Message envelope**

Every message has the same shape:

```json
{
  "id": "msg-9f2",
  "type": "task.assigned",
  "request_id": "req-42",
  "task_id": "req-42/t2",
  "from": "manager",
  "to": "worker",
  "sent_at": "2026-12-05T19:50:00-05:00",
  "payload": { "input": "workspace/context/req-42/requirements.md" }
}
```

Only `payload` changes from one type to another. Types come from a short fixed list:

- `request.new`
- `task.assigned`
- `task.done`
- `task.blocked`
- `human.question`
- `human.answer`

A message from one agent to another is a `task.assigned` whose payload says `kind: message`, so it needs no type of its own. A task's payload also names the repos it needs.

**What is fixed and what each setup chooses**

- **Fixed core:** the envelope and the list of types.
- **Set by each setup:** which topics exist and who subscribes to them. This depends on the agents in use and the manager's agents.md.

## Managers

**What it does:** Scale comes from a hierarchy of managers, for example managers and the workers below them. There is no CEO tier: managers are the top level, and each channel points straight at a manager (R31). For work that crosses services, managers message each other as peers. Managers differ only in the size of work they own. Each one is an ordinary agent folder whose agents.md says how it plans and when handing work off pays. A manager can make small changes itself, on the team branch; delegating is its choice, never required (R22). A manager goes ahead without waiting for a human to approve its plan.

**One generic manager role:** the user deploys a single `manager` role with always-on copies, and no copy knows its service up front. A manager sends a task to the manager role, for example "own payments: spec here, branch here". A free copy takes a lease on that scope and owns it for the request, with its session and plan keyed by `req-42/payments`. One copy can hold several scopes. If a copy dies, its lease expires and another copy takes over the scope, reloading its session and plan. The entry manager, the one the channel points at, splits a cross-service ask and sends each scope to the manager role. Managers on different scopes coordinate by messaging each other as peers.

**Scope lease lock:** the lease goes through a small pluggable lock interface (acquire, renew, release). By default it uses the bus backend's key-value store, for example NATS KV or Redis `SET NX` with an expiry; the GCP equivalent is **OPEN**. A lease lasts 30 seconds and is renewed every 10 seconds. Git push rejection stays as the backstop.

Work grows in waves. A small design phase defines the areas and the interfaces between them. Then the work fans out to area managers, and each repeats the same step one level down. Results flow back up, with each manager checking its own team's work. Blockers go up only as far as needed.

How deep to split (50 agents or thousands) is behavior in the entry agent's agents.md, not core, within caps set in project.yaml (by default 3 levels deep and 10 direct reports per manager). The core must allow it:

- A manager can start other agents, including managers, during a request. The team is not fixed up front.
- Each agent knows its parent, so done and blocked go to its own manager.
- Each manager keeps one plan covering its piece (below).
- Many copies of the same agent folder can work different tasks at once.

The orchestration lives in each manager's own agents.md: the sequence, the dependencies and what runs in parallel. Anyone can change it by editing that file. Routing work through managers is a choice written there, not hardcoded in the core. The manager role itself is core: every department must have one (validate fails without it), and the runner gives it built-in powers for planning, scope leases, merging, criteria checks and receiving failures (R22). A role is a manager when its soul.md header says kind: manager.

**Plan per manager:** each manager keeps one plan per scope it owns, at context/\<req>/\<scope>/plan.md. It is the tracker, so there is no board. It lists the steps, who owns each one and its status, and only that manager writes it. Agents just do their task and publish `task.done` or `task.blocked` to their own manager. They never know who is next. The manager updates its plan and assigns the next steps. The plan file is also what a person reads to see progress, and what a restarted manager reads to pick up where it left off. It is also the team page (R23): it lists the team branch, the specs and who is on the team, and any agent that joins reads it first.

**Done and safety limit:** the plan holds the success criteria for its scope, and the manager decides when they are met (R33). The criteria are a checklist: each item is a command that must pass (for example pytest) or a review, added only when a second reader is worth its cost. There is no fixed review step. An optional safety limit (max rounds or a spend cap) makes the manager stop and report back with what's still failing.

**Always-on manager runtime:** managers are always on but light. The runner keeps the manager running and waits on its inbox, and calls the model only when a message arrives, so an idle manager costs little. The manager saves its session to the session store (below) regularly, and after a crash or restart it reloads that session and carries on. Workers come and go: their copies start for tasks and scale to zero when idle (R1, R20).

**In and out:**

- It reads its inbox (and `requests.new` if it is an entry agent).
- It publishes to `agent.<name>.tasks`, to its own manager, and to `humans.outbox` if its agents.md allows.
- It follows its own agents.md for the orchestration.
- It writes its plan file in the shared workspace.
- It reads the project file to know which agents and repos it can use, and picks the right repo for each task.

## Reviewer

The reviewer (R40) is a core role, like the manager: its `soul.md` says `kind: reviewer`, and a
department has at most one. It follows
[How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/).

It is always on and calls the model only when there is something to review. Every minute it lists
the open pull requests of the project's GitHub repos, whoever opened them, and reviews each new
commit. A manager's pushes wait until it calls `open_pull_request`, so half a fix is not reviewed. When someone else pushes while the
manager waits, the manager gets a message. No webhook is needed, so it also runs on a laptop.

| Step | What happens |
| --- | --- |
| Find | Four agents, each with one question: does the change solve its problem, fit the system, break something else, or open a security hole? `deep` asks each twice |
| Vote | Three other agents (`deep`: five) judge each finding. It needs most of the votes |
| Filter | Style, diagnostic and cleanup findings are dropped, then anything REVIEW.md rules out |
| Risk | One classifier picks the tier from `.github/RISK.md`. A second one can still ask for a person on a Low change. Path rules are plain code |
| Post | One GitHub review with a comment per finding, and two statuses on the commit: `vd/review` and `vd/approval` |

- **It can only read.** Its questions run with file reading and search, no shell, web or GitHub token. Code,
  not the model, posts to GitHub. CLAUDE.md, REVIEW.md and RISK.md come from the base branch, so a pull
  request cannot change the rules it is judged by.
- **The manager merges through it.** `open_pull_request` works once the plan's commands pass. The result comes
  back as a message to the manager's job. `merge` refuses while anything blocks, then merges one change at a
  time after running the commands again on the latest main, like a merge queue.
- **A review is paid for once.** It is saved before it is posted, so a crash or a GitHub error in between only
  posts it again. A failed review is tried again after 1, 5 and 30 minutes, then the manager is told.
- **What it remembers** (the round, the last reviewed commit, the tier, who is waiting) is in the blob store,
  not in comments that others can edit.
- **Who is a person:** someone with write access who is not the account the department uses. This is why the
  department needs its own GitHub account.

**OPEN:** an agent that ignores its rules could set the two statuses itself, because agents share one GitHub
token (R7). The reviewer corrects a wrong status on its next look, within a minute. In a cluster, the
`<project>-reviewer-secrets` secret can give the reviewer its own `GH_TOKEN`, and the shared one then needs no
access to commit statuses. Both tokens must belong to the department's one GitHub account, or an approval by
the other one would count as a person's. Two gaps stay: on a laptop all agents run as one user, and NATS has no login, so an
agent could still change what the reviewer remembers.

## Session store

**What it does:** It keeps each agent's working context between runs, keyed to the job it belongs to, so an agent called again for that job picks up where it left off (R32). Always-on managers also save to it regularly, so a crash loses nothing.

**In and out:** The runner loads an agent's session for a job and saves it back. Managers write to it while they run.

**Mechanism:** a pluggable session store adapter (save and load). Sessions live in an object storage bucket, keyed by request/scope/agent. GCS and NATS object store come first, S3 and Azure later. The Terraform samples create the bucket. The scope lease lock (see Managers) stops two copies from loading the same session. An always-on manager saves its session after every message it handles.

## Budget enforcement

**What it does:** The platform caps spend, with a hard stop per run. Agents are never trusted to limit their own spend.

**In and out:** It limits the agent containers. It measures spend per agent, role and task (requirement R4).

**Open questions:**

- **OPEN:** What dollar ceiling applies at peak load?

## Observability

**What it does:** It shows what the department is doing (R36). Each runner publishes an event to the `events` topic when a task is started, done, blocked or failed, with its cost. A manager also publishes a turn event for each message it handles, with that turn's cost. A `status` command reads these events now. A web dashboard UI is planned for phase 2. OpenTelemetry export is optional.

**In and out:** Every runner publishes to `events`. The `status` command subscribes to it, and later the dashboard will too.

## Agent containers

**What it does:** Every agent runs from one base Docker image that loads an agent folder. Each agent works on its own task topic and reports back to its own manager (its parent). Many copies of the same agent folder can run at once, each on a different task.

**In and out:**

- Each agent reads `agent.<name>.tasks` and publishes done/blocked to its own manager. It can also message other agents or people when its agents.md says so.
- Agents read and write work files in the shared workspace.

## Agent folders

**What it does:** A folder defines one agent. These are the core files:

- `soul.md` is the canonical identity, with a fixed header: name, purpose and what it accepts (R25).
- `agents.md` is the workflow.
- Skills and MCPs come from the commons (below), plus the department's own `skills/` folder for skills only this department needs.

Besides name, purpose and accepts, the soul.md header can set: `kind` (manager or worker; a role is a manager when it says `kind: manager`), `model`, `effort`, `repos` (repos it always gets), `skills`, `max_budget_usd` (the hard cap per task), `timeout_minutes` and `retries`; plugins lists extra commons plugins this agent uses (see Commons). For example:

```yaml
---
name: worker
purpose: Takes one task from a manager to done on the team branch, using the skills that fit.
accepts: A task from a manager with its goal, the repos, the files it owns and its success criteria.
kind: worker
model: claude-opus-5-5
skills: []
plugins: []
web: false                # true: allow the SDK's built-in WebFetch and WebSearch
repos: []
max_budget_usd: 5
timeout_minutes: 30
retries: 3
---
```

A folder can hold any other files too. To share a whole setup, share a folder of agents, including the manager's.

**In and out:**

- The base image loads the folder.
- Each agent declares in its own config which repos it needs, for example `repos: [backend]`. When a task starts, the runner clones those repos fresh, for every task, into `workspace/repos/`. A task can also name repos it needs, and the shared library and the context repo are always cloned too. The repos are not baked into the image at build time.

## Commons (shared skills and MCPs)

**What it does:** one private git repo, the commons, holds the skills and MCP servers that every product shares (R10). This department's agents load it, and so can people in Claude Code or Codex and any app built on the Claude or OpenAI agent SDKs. The first commons is `github.com/matiascshaha/agent-commons`.

**Layout:** the commons follows Agent Plugins 1.0 ([agent-plugins.org](https://github.com/agentplugins/agent-plugins-spec)), an open, vendor-neutral standard for packaging skills and MCP servers, maintained by people from OpenAI, Microsoft, Google DeepMind, Amazon, Cursor and Vercel. Codex reads it as is. Claude Code does not read it yet, so `vd commons build` generates Claude's files from it. One catalog file, `.claude-plugin/marketplace.json`, is read by both Claude Code and Codex.

```
agent-commons/
  commons.yaml                      the commons' name and owner
  .claude-plugin/marketplace.json   generated catalog (Claude Code and Codex read it)
  plugins/
    code-review/                    one plugin per job; reviews a change and gives a verdict
      README.md                     what it does and when to use it
      plugin.json                   Agent Plugins manifest: name, version, description
      skills/code-review/SKILL.md   a single-skill plugin names the skill after itself
      .claude-plugin/plugin.json    generated for Claude Code
    requirements-doc/               writes a requirements doc in our structure
    testing/                        writes and runs tests, reports failures
    system-design/                  designs the structure for parallel work
    first-principles/               opt-in: the first-principles recipe (R34)
    <plugin with an MCP server>/
      mcp.json                      Agent Plugins MCP servers (pinned, no secrets)
      .mcp.json                     generated for Claude Code
```

**Web access is built in, not a plugin (decided Dec 11).** The Agent SDK ships WebFetch and WebSearch, so the commons no longer carries a web plugin with an MCP fetch server: it duplicated the built-in tools and added a pinned package to every image that used it. An agent that needs the web sets `web: true` in its soul.md, and only those agents get the two tools; the rest have no web access, which keeps per-agent opt-in. A commons MCP server is for what the SDK does not have.

A plugin is a bundle of skills and MCP servers for one job, which agents take as one unit. The commons follows the shape of Anthropic's official plugin marketplace (anthropics/claude-plugins-official): one small plugin per job, named in kebab-case after it, each with a README, so an agent lists exactly what it needs and no plugin grows into a grab bag. Plugin names are permanent, because departments refer to them; a new job gets a new plugin. Each skill is a folder with a SKILL.md, in the open Agent Skills format. Each MCP server is pinned to an exact package version (for example `uvx some-mcp==1.2.3`) or is a server URL the owner runs. Secrets never go in the commons, as the standard requires: an MCP server that needs a credential gets it from the environment of the agent that runs it.

**Commands:** `vd commons init` creates a commons. `vd commons build` regenerates the catalog and Claude's files. `vd commons check` runs in CI and fails if a generated file is out of date, a plugin or skill breaks the standard, an MCP server is not pinned to an exact version, or a value looks like a secret.

**Using it:** project.yaml names the commons, the ref and the plugins every agent gets; an agent's soul.md can add more:

```yaml
commons:
  url: github.com/matiascshaha/agent-commons
  ref: stable          # a tag to follow, or an exact commit to pin
  plugins: [requirements-doc, system-design, code-review, testing]   # every agent gets these
```

**Loading: baked into the image at build time (decided Dec 11).** `vd build` resolves the ref to one commit, copies the plugins each agent uses into that agent's image (`/opt/vdept-commons/plugins/<plugin>`), records the commit as image labels (`vdept.commons.url`, `vdept.commons.ref`, `vdept.commons.commit`) and pre-installs the plugins' pinned `uvx` MCP servers, so they start with no download. In a cluster the runner gives the agent those baked folders through the Agent SDK's plugins option; nothing is fetched at task start. A local `vd run` has no baked copy, so it still resolves the ref at each task start and fetches that commit (cached per commit). A new commons release reaches a cluster with the next `vd build` and deploy; rollback means deploying an earlier image, or moving the tag back or pinning an earlier commit and rebuilding.

Why build time, not task start:

- **Reproducible:** an image runs exactly the commons commit it was built and tested with, and its labels say which. A moved tag cannot change a running department between tasks.
- **No GitHub dependency at runtime:** a GitHub outage, a rate limit or a deleted tag cannot stop agents, and pods need no outbound access to the commons host or to PyPI for the MCP servers.
- **No tokens in pods:** a private commons needs a read credential only on the machine that builds, never in the cluster.

Alternatives considered:

- **Claude Code plugin seed (`CLAUDE_CODE_PLUGIN_SEED_DIR`).** Anthropic documents it for containers that can't clone at runtime: install a marketplace into a seed folder at build time and enable plugins through `enabledPlugins` settings. It fits Claude Code reading settings. Our runner already passes exact plugin folders per agent through the SDK's plugins option, which needs no marketplace install, no settings file and no `claude` CLI step at build time, and keeps per-agent selection in `soul.md`. Revisit if agents ever need the marketplace itself, such as plugin dependencies.
- **Skills served over MCP.** An MCP server that hands out skills fits skills that differ per user or need live data, because the server can answer per caller. Our commons skills are the same for every agent, and the Agent SDK has no support for loading skills from an MCP server today, so this is deferred.

The department's own `skills/` folder works as before: the skills an agent lists there are written into its instructions, so it always follows them, while commons skills are loaded when the agent needs them.

**Safety:** agents read the commons but cannot push to it: in a cluster it is a read-only copy in the image, and locally the runner fetches it with a read-only credential; it is never one of the agent's work repos. An MCP runs inside its agent's own container, with only that agent's access and secrets. validate checks that the commons and ref exist and that every plugin an agent names is there.

**In and out:** `vd build` reads the commons and bakes it into the images; a local `vd run` reads it at task start. People change it through pull requests to the commons repo, and departments move to a new version by moving the tag or the pin.

## Shared workspace

**What it does:** This holds the actual work. Messages on the bus point to these files and don't carry them. It has two canonical paths:

```
workspace/
  repos/                 repos this agent needs, cloned fresh per task
    mobile/
    backend/
  context/               its own git repo (the context repo)
    architecture/        the project's architecture record (R38); only the architect writes it
    req-42/
      requirements.md
      ui-spec.md
      payments/
        plan.md          one per scope; only its owner writes it
```

- `repos/` holds the code. Agents edit there, on the team branch for their assignment (R23). Devs commit directly to it, each on separate files.
- `context/<request>/` holds the plans of every manager working on the request, plus requirements and specs. It belongs to the request, not to any one repo, so work across several repos is no problem.

**In and out:** Agents read and write it. Each manager writes its own plan file in `context/<request>/`.

One writer per plan, with git as the backstop: a conflicting push is rejected.

**Repos:** each agent clones the repos it needs fresh for every task, into its own container. There is no shared volume. A worker's clone gets the repo's `pre-commit` hooks when the repo has a `.pre-commit-config.yaml`, so its own formatters and linters run on the changed files at every commit, before any review; the first install downloads the hooks' tools, so a cluster without internet access goes without them. A node-level cache may come later if cloning gets slow.

## Architecture (consistent design across sessions)

**What it does:** It keeps a project's design the same from one session to the next, at every scale, and lets it change only on purpose (R38). Designed Dec 14; **none of it is built yet**.

**Two layers hold what was decided:**

| Layer | What it holds | Where | Who changes it |
| --- | --- | --- | --- |
| The standard | What good code means, as concrete rules: one job per file, where shared code goes, how folders are organized | The commons, the same for every project | Only the person |
| The record | One project's decisions, and the person's corrections | `architecture/` in the context repo | Only the architect |

The standard picks a side where good practices conflict, so no session has to. The architect applies it to a project and decides only what it leaves open. The text of the standard is **OPEN**: it is drafted once with the person, then fixed.

**The architect** is an agent with two settings that make it different: at most one copy (R20), so decisions are made one at a time, and it is the only agent that can write the record. It starts on demand and scales to zero, because the record holds the memory, not the agent.

**One change, start to finish:**

1. The manager plans the work and reads the record.
2. If the plan needs a decision the record does not have, the manager asks the architect over the bus. On a new project the record is empty, so the first request always does.
3. The architect reads the record and the code, decides, writes the decision with its reasons, and replies with the rules for this change.
4. The manager puts those rules in the worker's task message.
5. A fresh reviewer, never the agent that wrote the change, checks it against the standard and the record before it merges. This is a success criterion in the manager's plan (R33). A new decision hidden in the change goes back to the architect.

**The person's corrections** go from whichever agent receives them to the architect, which records them as the person's. They are final: if a feature seems to need a different choice, the architect asks the person. It can revise its own decisions itself.

**Old code:** each decision says what happens to code written before it. Either it is updated in the same change, or it is labelled "don't copy" with a plan to remove it.

**The record (proposed shape):** it holds only what the code cannot show. It does not describe the folder structure or list files.

```
context/architecture/
  map.md          short; every agent reads it: goals, non-goals, the person's
                  corrections, "don't copy" labels, and which area file covers what
  areas/<area>.md read only for work in that area; each rule has its reason,
                  a file to use as the model, and the check that enforces it
  history/        reasons and rejected options; only the architect reads it
```

A rule that a machine can check (allowed imports, naming, where files go, file size) becomes an automatic check in the code repo. The reviewer covers what a machine cannot judge, such as whether a class has one job.

**Protection:** the system refuses a change to the record from any agent but the architect. How is **OPEN**: today every agent gets a writable copy of the context repo, the runner pushes what changed in it, and all agents share one GitHub token. The automatic checks need the same protection, so that a worker cannot loosen a check to pass it.

**Cleanup pass (R39):** a recurring job looks at the whole codebase, because a reviewer sees only one change at a time. It removes duplicated code and code labelled "don't copy", and tells the architect when the record no longer matches the code. It works without asking the person, and its changes go through the same review. What needs a new decision goes to the architect. It never acts against a correction; if one looks out of date, it asks the person.

**Measuring it:** three eval tasks, each run with and without this design, to see whether it earns its cost. The first is built first.

- **A correction sticks:** the person corrects a design choice in one session; a feature built in a later session still follows it.
- **Old code is not copied:** the project has an old and a current pattern; new code follows the current one.
- **Two requests agree:** two features built separately end up structured the same way.

**What the evidence says:**

- Agents copy the code around them, and an explicit written rule is what overrides it ([Precedent or Intent](https://arxiv.org/abs/2610.38244)).
- When instructions and code disagree, agents mostly follow the instructions, so a stale record produces wrong code ([Stale Instruction Files](https://arxiv.org/abs/2610.30571)).
- Overviews of a repo do not help agents ([Evaluating AGENTS.md](https://arxiv.org/abs/2602.11988)). OpenAI replaced one large instruction file with a map of about 100 lines ([Harness engineering](https://openai.com/index/harness-engineering/)).
- Automatic checks get higher compliance than prompts ([ContextCov](https://arxiv.org/abs/2603.00822)), and AI review against decision records is often wrong ([ADR violations](https://arxiv.org/abs/2602.07609)).
- No controlled study was found that shows decision records reduce drift. That is why the evals matter.

## Project file

**What it does:** The unit of work is a project, which can span several repos. Each project has one canonical file, project.yaml, that defines the team: its repos, its agents, routes, optional relationships and channel adapters. Deployment settings (the image registry, the bus address and copies per role) go in the Helm values.yaml. For example (formats are illustrative):

```yaml
# project.yaml: the team
project: dating-app
repos:
  - name: mobile
    url: github.com/matias/dating-app-mobile
  - name: backend
    url: github.com/matias/dating-app-api
  - name: shared
    url: github.com/matias/dating-app-shared
  - name: context
    url: github.com/matias/dating-app-context
shared_library: shared     # R37
context_repo: context      # R14
commons:                   # R10; shared skills and MCPs
  url: github.com/matiascshaha/agent-commons
  ref: stable
  plugins: [requirements-doc, system-design, code-review, testing]
agents:                    # split by capability, not job title (R9)
  - manager
  - worker
  - browser-worker         # a worker whose image adds a browser, for UI tests
routes: []                 # R21; no match = back to reply_to
relationships:             # optional (R24); omit = anyone can message anyone
  - agent: browser-worker
    can_message: [manager]
limits:                    # R3
  max_depth: 3
  max_reports: 10
channels:
  - adapter: slack
    target: manager
    credentials: slack-token   # a Kubernetes secret
```

```yaml
# values.yaml: the deployment
registry: us-docker.pkg.dev/my-proj/agents
bus: nats://bus:4222
copies:
  manager: { min: 1, max: 1 }
  worker: { min: 0, max: 3 }
```

**In and out:** Managers read it to know which agents they can use and which repos exist. The repos it lists are cloned into `workspace/repos/`.

## Build and deploy

**What it does:** This turns the agent folders into a running department. Kubernetes is the only target. Local runs use a local cluster such as kind or minikube. The library generates what's needed, and deploying is an optional convenience (R16).

**Images and registry**

- By default, an agent's image is the library base image plus its folder. Only agents that need extra tools, such as a browser for a UI tester, add their own Dockerfile in their folder.
- The image registry is set once in the Helm values.yaml, or passed to push with a --registry flag. Image names follow `<registry>/<project>-<agent>:<version>`.
- Pushing uses the user's existing Docker login, so the library never handles credentials.

**Commands**

| Command | What it does |
| --- | --- |
| `build` | Builds each agent's image. |
| `push` | Pushes the images to the registry. |
| `generate` | Renders one Helm chart for the whole department into files. This is the canonical step: people can inspect the chart or apply it their own way, for example with Argo CD. |
| `deploy` | Applies the chart to the cluster with Helm. It's a convenience only. |
| `ship` | Runs `build`, `push` and `deploy` together. |
| `setup` | Creates every stream, bucket and role queue on the bus. The chart runs it as a job on every install and upgrade, so KEDA can watch a role's queue before its first copy starts. |
| `status` | Shows what is running, from the events topic: started, done, blocked, failed and cost (see Observability). |

The steps are separate because CI pipelines usually build and push on every merge, but deploy on approval. build (images) and generate (deploy files) stay separate commands. The user sets only two things: the registry and the cluster.

**What the Helm chart contains**

- every agent, with its name and the bus address filled in
- always-on managers, which stay running but light and keep their session
- ephemeral agents, which scale from zero, for example with KEDA
- the bus: either an in-cluster one like NATS, or a pointer to a managed one like GCP Pub/Sub
- the channel adapters
- values.yaml with the deployment settings: the image registry, the bus address, and min and max copies per role
- the events topic (see Observability)

**Terraform samples:** these are clearly labelled samples in `samples/terraform/`, separate from the library, for GCP (GKE Autopilot, Artifact Registry, GCS) and AWS (EKS Auto Mode, ECR, S3). One `terraform apply` creates the cluster, the registry, the session bucket and KEDA. Until the Pub/Sub bus (R11) exists, the bus is the chart's in-cluster NATS. Terraform builds the infrastructure, which rarely changes. Helm puts the department on top of it, which changes whenever an agent changes.

**In and out:** It reads the project file and the `agents/` folder. It writes images to the registry, the Helm chart to files, and optionally a release to the cluster.

**Open questions:**

- **Decided (Dec 10):** image versions are the department's git commit, with `-dirty` when its folder has uncommitted changes, followed by the library version and a hash of the library, then the commons commit when there is a commons (`<commit>[-dirty]-vd<version>-<hash>[-c<commons commit>]`), so a library upgrade or a moved commons tag gives new tags; `--version` replaces the whole version.
