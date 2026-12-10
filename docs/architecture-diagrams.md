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
        workers["Worker copies"]
        browser["Browser worker<br/>(image adds a browser)"]
    end
    folders["Agent folders<br/>soul.md, agents.md"]
    commons["Commons (R10)<br/>skills and MCPs"]
    workspace["Workspace and git<br/>Specs, plans, code<br/>Context repo on GitHub"]
    sessions["Session store (R32)<br/>Context per job<br/>Object storage bucket"]
    budget["Budget enforcement<br/>Platform caps spend<br/>Hard stop per run"]

    people <--> adapters
    adapters <-->|"each channel points straight at a manager (R31, project.yaml)"| bus
    bus <--> agents
    folders -->|"loaded by base image"| agents
    commons -->|"loaded at task start"| agents
    agents <-->|"work and state"| workspace
    agents <-->|"sessions"| sessions
    budget -->|"caps spend"| agents
```

- **Scaling:** each role is deployed once; KEDA scales it on queue depth, between a min and max number of copies set in the Helm values.yaml.
- **Routes for results (R21):** set by config in project.yaml, not by a model; the same result always takes the same route.
- **Always-on or ephemeral:** managers are always on but light and save their session often; workers come and go, with a cold start of seconds to a minute.
- Agents are split by capability, not job title (R9): a general worker, plus an agent only where something differs, like the browser worker's image. Know-how such as code review, testing or system design comes from skills in the commons.

The core has two concepts: the agent and the required manager role (R22). People reach agents through channel adapters, and channel config decides which agent gets a message. Every message travels on the pub/sub bus, where every job has a mailbox and tasks carry reply\_to and a git branch. Each role is deployed once from the base image plus its agent folder, and KEDA scales its copies on queue depth between a min and max set in values.yaml. Where a finished result goes next is set by routes in project.yaml (R21). Agents are split by what they need, not by job title, and take their know-how from skills (R9). The manager is a required core role with built-in powers: planning, scope leases, merging, criteria checks and receiving failures. There is no CEO tier: managers are the top level, always on but light, and each channel points straight at one; managers message each other as peers. Each agent's session is kept in a session store (R32). State lives in the shared workspace and git branches, under a platform-enforced budget.

## 2. An agent is a folder

```mermaid
flowchart TB
    subgraph container["Container: base image plus agent folder"]
        direction TB
        runner["Runner (in the base image)<br/>Owns the bus, git and routing<br/>The agent never touches the bus"]
        harness["Harness (agent loop around the model)<br/>Adapter: folder + task in, outcome out<br/>Default: the Claude Agent SDK"]
        folder["Agent folder + commons plugins<br/>soul.md: identity<br/>agents.md: goal and what done means<br/>skills and MCPs from the commons"]
        s1["1. Subscribe to the role's topic and wait"]
        s2["2. Pull one task (atomic: no other copy gets it)"]
        s3["3. Clone repos fresh, branch, context, commons, mailbox"]
        s4["4. Start the harness: folder + task as prompt"]
        s5["5. Work: read and write code, run tests<br/>Loads skills when the task calls for them"]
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

Every agent is a folder with soul.md and agents.md, run by one base image, plus the commons plugins it uses for skills and MCPs. Inside the container, the runner owns the bus, git and routing, and the harness runs the agent loop around the model. Where a result goes next comes from routes in config (R21), not from agents.md.

## 3. Example: software request

```mermaid
flowchart TB
    person(["Person"])
    channel["Build channel<br/>Slack, routed to a manager"]
    app["Manager copy, scope: app<br/>Entry manager for the build channel<br/>Plans the ask; makes small changes itself"]
    design["Worker: design<br/>uses the system-design skill"]
    backend["Manager copy, scope: backend<br/>Same manager role, always on<br/>Took the backend scope by task"]
    buildApp["Workers: build the app<br/>one per piece, own files"]
    buildBackend["Workers: build the backend<br/>one per piece, own files"]
    reviewBackend["Worker: review<br/>uses the code-review skill<br/>only where a review is worth it"]

    person <--> channel
    channel -->|"names its entry manager (R31)"| app
    app <-->|"design task"| design
    app <-->|"scope task, then peer messages"| backend
    app <--> buildApp
    backend <--> buildBackend
    backend <--> reviewBackend
```

Workers on one scope run in parallel on separate files of the same team branch. Results go back to the manager that assigned them, and fixes reuse the same branch. A review is a success criterion only where a second reader is worth the cost (R33). Each manager decides whether to do a piece itself or hand it off (R22). The entry manager splits a big ask across services. OPEN: how peer managers coordinate.

The manager is a required core role (R22); the workers are copies of one general worker role, and the skills they load (system design, code review, testing) make the difference, not job titles (R9). The build channel points straight at the app manager, its entry manager. It asks a worker for a design first, plans the ask and sends the backend scope as a task to the manager role, where another copy takes it and works with it as a peer. Both managers are always on but light; workers come and go.

## 4. How agents cross-communicate

```mermaid
flowchart TB
    people(["People"])
    adapters["Channel adapters<br/>Slack, Jira, others"]
    bus[["Pub/sub bus (fixed core)<br/>Small signals only; the work lives in the shared workspace"]]
    support["Support manager"]
    mgr["Another manager"]
    worker["Worker"]
    any["Any other agent"]
    people <--> adapters
    adapters <-->|"to and from any agent"| bus
    bus <--> support & mgr & worker & any
```

Any agent can message any agent or a person; optional relationships in project.yaml can limit it (R24).

Example chain:

```mermaid
flowchart LR
    human1["Human"] --> support1["Support manager"] --> worker1["Worker<br/>runs diagnostics"] --> support2["Support manager"] --> human2["Human"]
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

- Every box is an ordinary agent folder: the manager boxes are copies of the one manager role, owning scopes of different sizes.
- Down: hand off a piece of the work, when that pays; a manager can also do small work itself. Up: done or blocked, to its own parent.
- Each manager keeps one plan for its piece. Each scope's plan lives at `context/<request>/<scope>/plan.md`, written only by its manager.
- How deep to split (50 agents or thousands) is behavior in the top manager's agents.md, not core, within the limits in project.yaml.

Each manager is an ordinary agent folder that breaks its piece down and hands it off when that pays, starting agents (including managers) as needed. Results flow back up with each manager checking its team, and blockers go up only as far as needed.

## 6. Example happy path: a dating app request

```mermaid
sequenceDiagram
    participant P as Matias<br/>build channel
    participant A as Manager copy<br/>scope: app
    participant W as Workers<br/>copies, with skills
    participant B as Manager copy<br/>scope: backend
    P->>A: 1. build a dating app
    A->>W: 2. design services, endpoints, infra, code rules (system-design skill)
    W->>A: 3. done: design
    Note over A,B: App manager plans it and assigns the backend scope
    A->>B: 4. task to manager role: own backend
    par in parallel
        B->>W: 5. code, one worker per piece
    and
        B->>W: 5. tests (testing skill)
    end
    W->>B: 6. done: code and tests
    B->>W: 7. review the shared API (code-review skill)
    rect rgba(47, 111, 223, 0.12)
        W->>B: 8. changes requested
        B->>W: 9. fix on the same git branch
    end
    W->>B: 10. fix done
    B->>B: 11. check_criteria: tests pass, review approved
    B->>A: 12. backend done, merged
    A->>P: 13. app ready
```

Example only. Every arrow between lanes is one bus message. Both manager lanes are copies of one always-on role, and the worker lane is copies of the general worker role, each using the skill its task calls for. The backend manager asks for a review because its API is shared; a small, well-tested change would skip it. Highlighted: the review fix loop. The app manager runs its own workers in parallel (not drawn).

Example only: Matias posts in the build channel asking for a swipe-style dating app where every profile is an AI bot. The app manager gets a design from a worker, plans the ask and assigns the backend scope to another copy of the manager role. Each manager has its pieces built and checked against its success criteria, and the backend manager reports back to its peer.

## 7. Shared workspace (R23)

```mermaid
flowchart TB
    mgr["Manager<br/>creates branch and team page<br/>may commit small changes itself"]
    page["Team page: the plan file<br/>branch, spec links<br/>who is on it, status / PRs<br/>joining agents read it first<br/>lives in the manager's plan:<br/>context/#lt;req#gt;/#lt;scope#gt;/plan.md"]
    workerA["Worker A<br/>own files"]
    workerB["Worker B<br/>own files"]
    branch[["Team branch req-42/payments<br/>workers commit directly, each on own files"]]
    check["Workers that test or review<br/>pull the branch"]
    merge["Merge to main<br/>the scope's manager merges<br/>once the criteria pass"]
    mgr -->|"creates"| page
    mgr -->|"tasks carry the branch"| workerA & workerB
    workerA & workerB -->|"commit"| branch
    mgr -->|"small changes"| branch
    page -.->|"links"| branch
    branch -->|"pull to test and review"| check
    branch -->|"merge"| merge
```

Adjacent work is split up front: the manager assigns files (from a design, when there is one), and whoever finishes second rebases.

Chosen direction for R23: each assignment gets one team branch and one team page. The manager creates both, every task message carries the branch, and workers that test or review pull the same branch the others commit to. The scope's manager merges team branches (R23). The team page is the manager's plan file, and workers commit directly to the team branch, each on separate files.
