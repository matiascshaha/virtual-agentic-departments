# Virtual Department: Architecture Diagrams (provisional)

> This file is the source of truth: change the docs here, through pull requests. The diagrams are Mermaid, which GitHub renders. The [Claude Doc](https://claude.ai/artifact/KzX6QVKGE3cAhGD1yRiT6U) it started from is no longer updated. See also [Requirements](requirements.md), [System design](system-design.md) and [Architecture diagrams](architecture-diagrams.md).

Dec 5, 2026 · @Matias Perichon

Provisional sketch to iterate on. It shows only what Matias has decided so far; anything marked OPEN is undecided. The original drawings stay in [Virtual Department: Architecture Diagrams](https://claude.ai/artifact/QmR3WLUb4jkqvHuyHpvg8D).

## 1. System components and how they connect

```mermaid
flowchart TB
    people(["People<br/>ask and answer"])
    subgraph adapters["Channel adapters"]
        direction LR
        slack["Slack"]
        jira["Jira"]
        other["Other channels"]
    end
    bus[["Pub/sub bus (fixed core)<br/>Pluggable backend: Redis or NATS locally, GCP Pub/Sub in the cloud<br/>Every job gets a mailbox; tasks carry reply_to and a git branch<br/>Runners publish events; the status command reads them (R36)"]]
    subgraph agents["Agents: one base image plus an agent folder"]
        direction LR
        mgrApp["Manager copy: app"]
        mgrBackend["Manager copy: backend"]
        dev["Developer"]
        support["Support agent"]
    end
    folders["Agent folders<br/>soul.md, agents.md<br/>skills, MCPs, any files"]
    workspace["Workspace and git<br/>Specs, plans, code<br/>Context repo on GitHub"]
    sessions["Session store (R32)<br/>Context per job<br/>Object storage bucket"]
    budget["Budget enforcement<br/>Platform caps spend<br/>Hard stop per run"]

    people <--> adapters
    adapters <-->|"each channel points straight at a manager (R31, project.yaml)"| bus
    bus <--> agents
    folders -->|"loaded by base image"| agents
    agents <-->|"work and state"| workspace
    agents <-->|"sessions"| sessions
    budget -->|"caps spend"| agents
```

- **Scaling:** each role is deployed once; KEDA scales it on queue depth, between a min and max number of copies set in the Helm values.yaml.
- **Routes for results (R21):** set by config in project.yaml, not by a model; the same result always takes the same route.
- **Always-on or ephemeral:** managers are always on but light and save their session often; workers come and go, with a cold start of seconds to a minute.
- Example titles only; the core knows one concept, the agent. Both managers are copies of one role, and titles differ only by agents.md, always-on or ephemeral, and routes.

The core has two concepts: the agent and the required manager role (R22). People reach agents through channel adapters, and channel config decides which agent gets a message. Every message travels on the pub/sub bus, where every job has a mailbox and tasks carry reply\_to and a git branch. Each role is deployed once from the base image plus its agent folder, and KEDA scales its copies on queue depth between a min and max set in values.yaml. Where a finished result goes next is set by routes in project.yaml (R21). Workers are example job titles that differ only by agents.md and routes. The manager is a required core role with built-in powers: planning, scope leases, merging, criteria checks and receiving failures. There is no CEO tier: managers are the top level, always on but light, and each channel points straight at one; managers message each other as peers. Each agent's session is kept in a session store (R32). State lives in the shared workspace and git branches, under a platform-enforced budget.

## 2. An agent is a folder

```mermaid
flowchart TB
    subgraph container["Container: base image plus agent folder"]
        direction TB
        runner["Runner (in the base image)<br/>Owns the bus, git and routing<br/>The agent never touches the bus"]
        harness["Harness (agent loop around the model)<br/>Adapter: folder + task in, outcome out<br/>Default: the Claude Agent SDK"]
        folder["Agent folder<br/>soul.md: identity<br/>agents.md: workflow<br/>skills, MCPs, any extra files"]
        s1["1. Subscribe to the role's topic and wait"]
        s2["2. Pull one task (atomic: no other copy gets it)"]
        s3["3. Clone repos fresh, branch, context, mailbox"]
        s4["4. Start the harness: folder + task as prompt"]
        s5["5. Work: read and write code, run tests<br/>Asks others via a send message tool"]
        s6["6. Report tool: outcome and summary<br/>done or blocked"]
        s7["7. Commit and push the branch"]
        s8["8. Look up the outcome in routes (R21)<br/>Send the next task with branch and reply_to"]
        s9["9. Ack, clean up, wait; KEDA may scale down<br/>Crash before ack: another copy gets it"]
        s1 --> s2 --> s3 --> s4 --> s5 --> s6 --> s7 --> s8 --> s9 --> s1
        runner -.- s1
        harness -.- s4
        folder -.- s4
    end
    bus["Pub/sub bus<br/>Tasks, messages, acks"]
    git["Git and workspace<br/>Branch per request, context"]
    model["Model<br/>Called by the harness"]
    container <--> bus
    container <--> git
    container <--> model
```

Harness alternatives: OpenAI Agents SDK, LangGraph. Where a result goes next is set by routes in config (R21), not agents.md.

Every agent is a folder with soul.md, agents.md, skills, MCPs and any extra files, run by one base image. Inside the container, the runner owns the bus, git and routing, and the harness runs the agent loop around the model. Where a result goes next comes from routes in config (R21), not from agents.md.

## 3. Example: software request

```mermaid
flowchart TB
    person(["Person"])
    channel["Build channel<br/>Slack, routed to a manager"]
    app["Manager copy, scope: app<br/>Entry manager for the build channel<br/>Always on but light; plans the ask"]
    arch["System architect (max 1 copy)<br/>Designs services, endpoints, infra<br/>and the code structure rules"]
    backend["Manager copy, scope: backend<br/>Same manager role, always on<br/>Took the backend scope by task"]
    devApp["Developer"]
    qaApp["QA"]
    devBackend["Developer"]
    qaBackend["QA"]
    revApp["Reviewer (many copies)<br/>Checks against the architect's rules"]
    revBackend["Reviewer (many copies)<br/>Checks against the architect's rules"]

    person <--> channel
    channel -->|"names its entry manager (R31)"| app
    app <-->|"design"| arch
    app <-->|"scope task, then peer messages"| backend
    app --> devApp & qaApp
    backend --> devBackend & qaBackend
    devApp & qaApp --> revApp
    devBackend & qaBackend --> revBackend
    revApp --> app
    revBackend --> backend
```

Developer and QA run in parallel. Review results go back through the manager; fixes reuse the same git branch. Example roles only: each title is an agent folder. No CEO tier: managers are the top level; workers come and go. The entry manager splits a big ask across services. OPEN: how peer managers coordinate.

Example roles, except the manager, which is a required core role (R22): each title is an agent folder, and its agents.md and routes define its job. The build channel points straight at the mobile app manager, its entry manager. The system architect runs as a single copy and its design routes back to that manager, which plans the ask and sends the backend scope as a task to the manager role, where another copy takes it and works with it as a peer. Each manager runs developer and QA in parallel, then a reviewer. Both managers are always on but light; workers come and go.

## 4. How agents cross-communicate

```mermaid
flowchart TB
    people(["People"])
    adapters["Channel adapters<br/>Slack, Jira, others"]
    bus[["Pub/sub bus (fixed core)<br/>Small signals only; the work lives in the shared workspace"]]
    support["Support agent"]
    dev["Developer"]
    mgr["Manager"]
    any["Any other agent"]
    people <--> adapters
    adapters <-->|"to and from any agent"| bus
    bus <--> support & dev & mgr & any
```

Any agent can message any agent or a person; optional relationships in project.yaml can limit it (R24).

Example chain:

```mermaid
flowchart LR
    human1["Human"] --> support1["Support agent"] --> dev1["Developer<br/>runs diagnostics"] --> support2["Support agent"] --> human2["Human"]
```

Replies find their way back: every job has a mailbox, and every task carries reply\_to.

The pub/sub bus in the fixed core carries every message. The core lets any agent message any agent or a person, but only managers are channel entry points (R31). Any agent can talk to any agent by default; optional relationships in project.yaml can limit this (R24).

## 5. Managers form a hierarchy

```mermaid
flowchart TB
    top["Manager<br/>Top level (example title)"]
    areaLeft["Area manager<br/>Owns one area"]
    areaRight["Area manager<br/>Owns one area"]
    leadA["Feature lead<br/>Owns one feature"]
    leadB["Feature lead<br/>Owns one feature"]
    more["More leads and workers"]
    workersA[["Workers"]]
    workersB[["Workers"]]
    top <--> areaLeft & areaRight
    areaLeft <--> leadA & leadB
    areaRight <--> more
    leadA <--> workersA
    leadB <--> workersB
```

- Every box is an ordinary agent folder.
- Down: hand off a piece of the work. Up: done or blocked, to its own parent.
- Each manager keeps one plan for its piece. Each scope's plan lives at `context/<request>/<scope>/plan.md`, written only by its manager.
- How deep to split (50 agents or thousands) is behavior in the top manager's agents.md, not core.

Each manager is an ordinary agent folder that breaks its piece down and hands it off, starting agents (including managers) as needed. Results flow back up with each manager checking its team, and blockers go up only as far as needed.

## 6. Example happy path: a dating app request

```mermaid
sequenceDiagram
    participant P as Matias<br/>build channel
    participant A as Manager copy<br/>scope: app
    participant R as Architect<br/>1 copy
    participant B as Manager copy<br/>scope: backend
    participant D as Developer<br/>copies
    participant Q as QA<br/>copies
    participant V as Reviewer<br/>many copies
    P->>A: 1. build a dating app
    A->>R: 2. design services, endpoints, infra, code rules
    R->>A: 3. done: design
    Note over A,B: App manager plans it and assigns the backend scope
    A->>B: 4. task to manager role: own backend
    par in parallel
        B->>D: 5. code
    and
        B->>Q: 5. tests
    end
    D->>B: 6. done: code
    Q->>B: 6. done: tests
    B->>V: 7. review against the architect's rules
    rect rgba(47, 111, 223, 0.12)
        V->>B: 8. changes requested
        B->>D: 9. fix on the same git branch
    end
    D->>B: 10. fix done
    B->>V: 11. review again
    V->>B: 12. approved
    B->>A: 13. backend done
    A->>P: 14. app ready
```

Example roles only. Every arrow is one bus message. Both manager lanes are copies of one always-on role. Review results go through the manager, and fixes reuse the same git branch. Highlighted: the review fix loop. The app manager runs steps 5 to 12 with its own workers in parallel (not drawn).

Example only: Matias posts in the build channel asking for a swipe-style dating app where every profile is an AI bot. The mobile app manager gets a design from the architect, plans the ask and assigns the backend scope to another copy of the manager role. Each manager runs code, tests and review, and the backend manager reports back to its peer.

## 7. Shared workspace (R23)

```mermaid
flowchart TB
    mgr["Manager<br/>creates branch and team page"]
    page["Team page: the plan file<br/>branch, spec links<br/>who is on it, status / PRs<br/>joining agents read it first<br/>lives in the manager's plan:<br/>context/#lt;req#gt;/#lt;scope#gt;/plan.md"]
    devA["Developer A<br/>own files"]
    devB["Developer B<br/>own files"]
    branch[["Team branch req-42/payments<br/>devs commit directly, each on own files"]]
    qa["QA<br/>tests the branch"]
    reviewers["Reviewers<br/>many copies"]
    merge["Merge to main<br/>the scope's manager merges<br/>once the criteria pass"]
    mgr -->|"creates"| page
    mgr -->|"tasks carry the branch"| devA & devB
    devA & devB -->|"commit"| branch
    page -.->|"links"| branch
    branch -->|"pull to test and review"| qa & reviewers
    branch -->|"merge"| merge
```

Adjacent work is split up front: the architect sets the structure, the manager assigns files, and whoever finishes second rebases.

Chosen direction for R23: each assignment gets one team branch and one team page. The manager creates both, every task message carries the branch, and QA and reviewers pull the same branch devs commit to. The scope's manager merges team branches (R23). The team page is the manager's plan file, and devs commit directly to the team branch, each on separate files.
