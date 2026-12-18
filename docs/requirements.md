# Virtual Department: Requirements

> This file is the source of truth: change the docs here, through pull requests. The [Claude Doc](https://claude.ai/artifact/SK4hY8PJS9qh9PNBWVKkeT) it started from is no longer updated. See also [Design](design.md) and [Reviewer requirements and design](reviewer/).

## 1. Summary

The virtual department is a two-tier fleet of persistent and ephemeral agents, each built from one canonical package, deployable on any platform, running in parallel, and managed on a dollar budget. Requirements below are high level; the acceptance criteria are proposals to confirm or change.

Tags: **\[placeholder\]** = proposed wording to replace; **\[restated\]** = taken from chat decisions, to confirm. Requirement IDs (R1–R37) are unchanged; R38 and R39 were added Dec 14, R40 on Dec 15, R41 and R42 on Dec 17, R43 to R46 on Dec 18.

## 2. Motivation and user story

**Motivation.** I want to offload all or most of a software development workflow to agents: build a product, then keep adding features on top of it, with as little manual work as possible. Today's agent harnesses can already do much of this. A virtual department streamlines it further:

- **More agents, more parallelism:** many specialized agents work at once instead of one assistant at a time.
- **Agents talk to each other:** they hand off, ask and review directly, the way a team does.
- **Powerful, packaged environments:** each agent is deployed with its own tools and MCPs, in a server image that reproduces the same environment every time.
- **Isolation keeps context small:** each agent sees only its own job, which avoids context bloat.

**User story.** I describe a product or feature in Slack. A manager plans it, splits the work across agents running in parallel, and builds, tests, reviews and iterates on its own until the result is really good, then ships it. Every change to a GitHub repo goes through a pull request that the PR bot reviews, and I am asked only when the risk calls for a person (R40). I step in only for decisions.

## 3. Goals

**\[placeholder\]** goal names, to reword. Each requirement in section 5 sits under one of these.

| ID | Goal | Requirements under it |
| --- | --- | --- |
| G1 | Users focus on agents, not infrastructure | R16–R19, R25–R30 |
| G2 | Users define their own agents and orchestration; the core knows the agent and the manager | R5, R9, R10, R21, R22, R24, R41, R42 |
| G3 | Agents work together as a department | R2, R3, R11–R15, R23, R37, R38, R39, R40, R45, R46 |
| G4 | Runs at scale and persists | R1, R8, R20, R36, R44, R48 |
| G5 | Safe and affordable to run | R4, R7, R43 |
| G6 | Works with the channels people already use | R6, R31, R47 |

## 4. Non-goals

**\[restated\]** from decisions already made. None are new.

- The library does not deploy for users; it generates deploy files the user runs (R16).
- Agents never deploy agents (R1).
- No orchestration templates; orchestration lives in each agent's file (R25).
- Hierarchy depth is not core. The manager role is required (R22), but the number of levels and the choice of workers are up to the user.
- The library never handles registry credentials (R17).
- Terraform samples are not part of the library (R19).
- Docker Compose is not supported. Kubernetes via Helm is the only target, including local runs on kind or minikube (R16).

## 5. Requirements

Open points for each requirement are in section 8. **Status \[placeholder\]:** Decided = confirmed; Proposed = acceptance criteria are still an early proposal; Open = direction set, mechanism not chosen.

### G1 Users focus on agents, not infrastructure

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| R16 | Library generates deploy files, never deploys | The generate command (R18) reads project.yaml and the agents/ folder and writes a ready-to-run deploy file, one Helm chart for Kubernetes. Kubernetes is the only target. Local runs use a local cluster such as kind or minikube. It includes the bus, a one-time setup step that creates every topic, the manager, every agent (base image plus its file, with agent name and bus address filled in from the naming rules) and the channel adapters. The user supplies secrets such as the Slack token and runs the file themselves. | Decided |
| R17 | Canonical images and registry | An agent's image is the library base image, plus what its environment adds (R42), plus its file. A Dockerfile belongs to an environment, not to an agent, and builds on the base image. The image registry is set once in the Helm values.yaml (push can also take a --registry flag), and image names follow `<registry>/<project>-<agent>:<version>`. Pushing uses the user's existing Docker login; the library never handles credentials. | Decided |
| R18 | Build and deploy commands | build builds the images, push pushes them to the registry, generate renders one Helm chart for the whole department, deploy applies it to the cluster with Helm, and ship runs build, push and deploy. In the chart each agent gets its name and bus address, each role's copies scale on the number of tasks waiting in its bus queue, using KEDA (Kubernetes Event-Driven Autoscaling). generate writes the KEDA scaling rules into the chart for each role, and the user installs KEDA once per cluster. The bus is in-cluster (like NATS) or managed (like GCP Pub/Sub). generate is the canonical step; deploy is a convenience only. The user sets only the registry and the cluster. build (images) and generate (deploy files) stay separate commands. | Decided |
| R19 | Terraform samples for infrastructure | Clearly labelled samples, separate from the library, create the cluster, registry, managed bus and database (R48) in one terraform apply. Terraform handles the infrastructure layer and Helm handles the department layer. There are samples for GCP and AWS (decided Dec 10), and each installs KEDA. Until the Pub/Sub bus (R11) exists, both use the chart's in-cluster NATS. | Decided |
| R25 | Canonical agent file | Every agent is one Markdown file, agents/\<name>.md: a YAML header with its name, purpose, what it accepts and its configuration (R42), then its system prompt. The file name is the agent name, and names are unique in a project (decided Dec 17; before, a folder with soul.md and agents.md). | Decided |
| R26 | Validation before shipping | A validate step checks every agent file, unique names, that every reference exists (routes, relationships, entry agents, repos), the deploy settings and that the department has a manager role. Errors, including a missing manager, stop build and deploy. | Decided |
| R27 | Derived names and addresses | Images, topics, mailboxes and deployments are derived from the project name plus the agent name. Users never write addresses by hand. | Decided |
| R28 | Central generated agent registry | Build compiles one read-only registry from the agent files (and optional relationships), and every agent reads that same copy. Agent data is never written anywhere else. This is how R24 is met. | Decided |
| R29 | Built-in discovery and messaging | Every agent gets built-in tools to list agents, describe an agent and send a message. Sending to a target outside the defined relationships is refused. | Decided |
| R30 | Project setup and starter agents | An init step creates the project skeleton: a manager, since every department needs one (R22), and one general worker. Know-how such as code review, testing and system design comes from skills (R10), not from more agents (R9). | Decided |

### G2 Users define their own agents and orchestration

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| R5 | Canonical, repeatable packaging | One versioned package defines an agent: role, skills, MCPs, model, limits. The same package yields the same agent anywhere. | Proposed |
| R9 | Agents are split by capability, not job title | Know-how is a skill, not an agent. | Decided |
| R41 | When to add an agent | Only when it needs at least one of these: other tools in its image, such as a browser; access the other agents must not have; another model or budget; to stay on all the time, like a manager, instead of starting for a task and stopping after; or to never run two copies at once, like the architect (R38). Everything else is a skill (know-how) or an MCP server (a connection to another system), listed in an agent's file (R10). | Decided |
| R42 | Environments, agents and sessions are defined separately | An **environment** defines the container an agent runs in: its installed packages and its network access. An environment lists its packages, or brings its own Dockerfile when packages aren't enough. An **agent** is a reusable, versioned configuration: its model, system prompt, tools, MCP servers and skills. A **session** is one run of an agent in an environment, with its own isolated container. The exception is an agent the user keeps always on, where one container handles many jobs (R1). Several agents can share an environment. An agent gets only the tools, MCP servers and skills its own file lists. This follows [Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview). | Open |
| R10 | Skills and MCP servers come from any repo | An agent's file lists its skills. Each one is a folder in the department or a link to a folder in any GitHub repo, so nobody needs a special repo to start. Skills use the open SKILL.md format, so they work with Claude Code, Codex and other tools. The file also lists the agent's MCP servers; each is an exact package version or a server the owner runs, and its secrets come from environment variables, never from a repo. Build copies each agent's skills into its image, with its MCP servers pre-installed, so a deployed agent never fetches them at runtime: runs are reproducible, do not depend on GitHub, and need no token for it. The exact commit of every linked skill is kept in a lock file in the department's git repo, and changes only when the user asks to upgrade. An MCP server runs inside its agent's own container, with only that agent's access. Web access needs neither: an agent opts into the Agent SDK's WebFetch and WebSearch with `web: true` in its file (decided Dec 11). | Decided |
| R21 | Configurable, deterministic agent routes | Where an agent's result goes next is configurable and deterministic: it is decided by configuration, not by a model. The same configuration and the same result always produce the same route. This covers only where a finished task's result goes; managers still split work and choose which roles to hand it to (R3). Routes are configured in project.yaml as a list of rules, for example from: worker, on: done, to: manager. When no rule matches, the result goes to the task's reply\_to. | Decided |
| R22 | Required manager role, sample workers | The manager is a core role. Every department has one, and the runner gives it built-in powers: planning, scope leases, merging, criteria checks and receiving failures. Its agent file still shapes how it plans and communicates. Workers: one general worker role by default, which the user can change or add to by capability (R9, R41). All roles, the manager included, are agent files (R25) that set their behavior, and whose result routing follows R21. There is no CEO tier: managers are the top level. Manager: one generic role, always on by default (R1), deployed once, that a channel points at (R31). A scope such as payments is a job assigned by task message. The copy that takes it owns that scope, with one owner held by a lease (30 seconds, renewed every 10 seconds). It does small work itself and hands parallel or separate work to workers, or a sub-scope to another manager copy; handing off is the manager's choice, never required. **It splits work by the context each piece needs, not by the kind of work:** the worker that builds a piece also tests it, since it already has the context, and work goes to separate workers only when the pieces are truly independent, such as components with clean interfaces or separate lines of research. Workers run in parallel for thoroughness, such as trying several approaches at once and keeping the best, not for speed: parallel work costs more and often takes longer (Anthropic's [Multi-agent systems: When to use them](https://claude.com/resources/articles/building-multi-agent-systems-when-and-how-to-use-them) (Jan 2026)). It checks the results against the criteria (R33) and reports to the person. For work that crosses services, managers message each other as peers. Workers: come and go; copies start for tasks and scale to zero when idle. | Decided |
| R24 | Agents and their relationships are defined in one place, without duplicate references | Each agent file describes what the agent is for and what it does. Every agent can see which agents are available and what each one is for and does. By default any agent can talk to any agent; optionally, the user can define relationships (e.g. a hierarchy) that limit who talks to whom. Optional relationships are configured in project.yaml as a list, for example agent: ui-designer, can\_message: \[manager, backend-dev\]. With no list, every agent can message every agent. The one exception is the manager: every department must have a manager role (R22). All other roles are fully user-defined. Related: R2, R11, R13. | Decided (met by R28) |
| R34 | First-principles reasoning is an opt-in skill | A first-principles skill (state the actual goal, list the hard constraints and facts, question assumptions, build the solution up from there) is available as an opt-in skill that users can add to their own agents. The sample department does not load it: recent models reason well on their own, and a forced reasoning recipe adds cost without better results (Anthropic's [Unhobbling agent harnesses](https://claude.dev/blog/unhobbling-agent-harnesses/) (Dec 2026)). | Decided |

### G3 Agents work together as a department

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| R2 | Agents cross-communicate | Any agent can message any other agent, or a human through a channel, over the bus (R11). Messages can flow along any chain, for example human to support manager to a worker (who runs diagnostics), then back to the support manager and back to the human. Channel entry points are managers only (R31). Every job (request, scope and agent) has its own mailbox, and every task carries reply\_to. Done, blocked and replies go to that mailbox, so they find their way back along any chain, and the copy that holds the job's lease reads it. A department can have several managers, so there is no single front door, and once a request is in, any agent can message any agent. Who talks to whom is set by configurable routes (R21), not hardcoded in the core. | Decided |
| R3 | Agents cross-manage, in a hierarchy of managers | Scale comes from a hierarchy of managers, for example the manager role (R22) and its workers. A manager is a copy of the core manager role (R22), and its agent file shapes how it breaks work down and hands it off; managers differ only in the size of work they own. During a request a manager can start other agents, including managers, so the team is not fixed up front. Starting one means publishing a task to that role's topic with its scope, spec and parent; any free copy of the role picks it up. Agents can only hand work to roles that are deployed and never invent roles at runtime. Each agent knows its parent and reports done or blocked to it, so blockers go up only as far as needed. Many copies of the same agent can work different tasks at once. How deep to split (50 agents or thousands) is behavior in the entry agent's file, not core, within caps set in project.yaml: by default at most 3 levels deep and 10 jobs per manager that have not reported back yet. A big ask that spans several services is split by the entry manager, the one the channel points at, which sends each scope to the manager role. | Decided |
| R11 | Pub/sub message bus for agent communication | The fixed core provides a pub/sub bus as the transport between agents and channel adapters. The bus sits behind a small interface, so backends are pluggable (for example Redis or NATS locally, GCP Pub/Sub in the cloud). Only small signals and messages go over the bus; the actual work (specs, code, tests) lives in a shared workspace. The core lets any agent message any agent or a human; who talks to whom is set by configurable routes (R21), not hardcoded in the core. | Decided |
| R12 | Each manager stores a plan for its piece | Planning is a built-in manager power. Each manager keeps one plan per scope it owns, a plain file that only it writes. The plan is the manager's tracker, and there is no separate task board to keep up to date: VD itself records who has each task and how it ended (R48). The plan lists every step with its owner, status and dependencies. Workers report done or blocked to their manager over the bus and never decide who goes next. The manager uses the plan to resume after a restart. | Decided |
| R13 | Canonical project file | The unit of work is a project, which can span several repos. Each project has one canonical file, project.yaml, that defines the team: its repos (name and URL), its agents, routes (R21), optional relationships (R24) and channel adapters (R31). Deployment settings (the image registry, the bus address and copies per role) go in the Helm values.yaml (R17, R20). Managers read it to know which agents they can use and which repos exist, and pick the right repo for each task. | Decided |
| R14 | Canonical workspace layout | The workspace has two canonical paths. `workspace/repos/` holds the repos an agent needs, cloned fresh for each task. There is no shared volume. Agents edit there on a branch per request. `workspace/context/` is its own git repo, the context repo, hosted on GitHub. Each scope's plan lives at context/\<req>/\<scope>/plan.md, next to the request's requirements and specs. Only the owning manager writes a plan, and git rejects a conflicting push as a backstop. | Decided |
| R15 | Agents declare the repos they need | Each agent declares in its own config which repos it needs. When a task starts, the runner clones `those repos fresh into that agent's workspace/repos/ for every task. A node-level cache may come later if cloning gets slow`. Code is never baked into the image at build time. When a repo has a `.pre-commit-config.yaml`, the runner installs its hooks in a worker's clone, so every commit there runs the repo's own format and lint checks on the files it changes. If they cannot be installed, the clone works without them, and the runner's own commit of leftover work skips checks that still fail rather than lose it. | Decided |
| R23 | Agents maintain and coordinate a shared workspace | For any task, the web of agents has a way to maintain, manage and coordinate its workspace: the files and the changes to them. Work is never fully siloed: a change can always be handed off to another agent, for example from the worker that wrote a change to one that reviews it, which can pick up the files and changes it needs. Agents working in parallel on adjacent code have a way to coordinate so their changes fit together. Each assignment gets one team branch (for example req-42/payments) that the manager creates and every task message carries. Workers commit directly to it, each on separate files the manager assigns (from a design, when there is one), and the manager can commit small changes itself; workers that test or review pull the same branch; whoever finishes second rebases. The team page is the manager's plan file, context/\<req>/\<scope>/plan.md: it also lists the branch, the specs, who is on the team, and status and PRs, and any agent that joins reads it first. **Changes are integrated through the code host, like a human team.** Agents use the code host (GitHub first) directly: they push branches, open PRs, review, resolve conflicts and merge, the same way people do. Merging is a built-in manager power. The scope's manager merges once R33's criteria are met. Any agent may merge (decided Dec 11: workers too); what matters is that nothing is merged before it is verified. Agents reach GitHub with one fine-grained token, GH_TOKEN, limited to the department's repos. Main is protected (a pull request and passing checks are required, branches must be up to date), and nobody force-pushes to main. | Decided |
| R33 | Work has success criteria and stops when they're verified | Managers define what "done" means for each piece: the entry manager for the request, each manager for its scope (in its plan), and each task message for its worker. Checking those criteria is a built-in manager power. A piece is done when its manager confirms that the success criteria in its plan are met (tests and checks pass, plus a review where the manager judged one worth its cost), never when the worker says so. An optional safety limit (max rounds or a spend cap) makes the manager stop and report back with what's still failing. Criteria are written as a checklist in the plan: each item is a command that must pass (for example pytest) or a review. A review is added only when a second reader is worth its cost, such as a risky change or a shared interface. The reviewer is a worker that starts fresh, without the context of the worker that built the change, so it judges the result and not the reasoning behind it; there is no fixed review step, except the check of each change against the architecture (R38) and the review of every pull request (R40). | Decided |
| R35 | Failures are handled at the lowest capable level | Transient infrastructure and service failures are retried automatically without losing or duplicating work. Work in progress and sessions are checkpointed often, so a crashed task resumes rather than restarts. Agents that stall or loop are stopped by timeouts. Remaining failures go to the manager that assigned the task (a built-in manager power), with what was tried, what failed and a suggested next step; the manager retries with feedback, reassigns, re-splits or escalates. The user is involved only for decisions or when limits are hit. Defaults: 3 retries with backoff, a 30-minute timeout per task (set per role), and a checkpoint after every model turn. | Decided |
| R37 | Shared code lives in one library, not in copies | When the same logic is needed in more than one service or repo, it is written once in a shared library that every service uses, never copied into each one. The project lists its shared library repo in project.yaml (for example a repo named shared). Whoever designs the work (a manager, or a worker using the system-design skill) decides what belongs in the library and sets its structure. Managers check the library before assigning work, and workers check it before writing new code. A worker that needs logic that already exists in another service, or that a second service will also need, moves it into the library instead of copying it. Reviews reject duplicated logic that belongs in the library. Services pin the library version they use. | Decided |
| R38 | A project's architecture stays consistent, and changes only on purpose | Design decisions and the person's corrections carry over to every later session and request, so nobody has to teach them again. Every change fits the project's current architecture, from the first request onward and at every scale: infrastructure, APIs, data and frontends, down to files and folders, modules, classes and functions. Agents follow what was decided, not whatever happens to be in the repo, such as code written before a decision. What good code means is written down once, as one standard for every project that agents cannot change, so no session applies its own idea of best practice. Within that standard agents decide the architecture, and the decisions are coordinated across the project, so two pieces of work never decide differently. The person's corrections are final until the person changes them. The architecture can evolve: when a new feature makes a different tradeoff worth it, the change is a deliberate decision with its reasons, and later work follows the new direction. An agent never drifts from the architecture silently: each change is checked against it before it merges. | Open |
| R39 | The codebase stays clean as it grows | A recurring job looks at the whole codebase, not just one change. It removes duplicated code and old code that was marked for removal, and reports when the written architecture no longer matches the code. It works without asking the person, and its changes are reviewed like any other. It never goes against the person's corrections. | Open |
| R40 | Every pull request is reviewed, and people are asked only where the risk is | Every change to the main branch of a GitHub repo goes through a pull request, reviewed by the PR bot: a separate project that lives outside this library and follows Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/) (Oct 2026). Agents review the pull request, a risk tier decides how many people must approve, and nothing merges until it passes. The department opens pull requests and merges only once the PR bot's checks pass; it does not review pull requests itself. The bot's requirements are drafted in [Reviewer requirements](reviewer/requirements.md) until they move to its own repo. | Decided |
| R45 | A working agent hears new messages | A message sent to a worker's job while it works reaches the worker during that task, not after it: after its next tool call, or before it ends if it makes no more. So a manager can correct a task without stopping it, a person's answer reaches the worker that asked (R2), and workers can share what they find. Messages never interrupt a step. A message is not lost when a run fails or a copy crashes: the next attempt gets it again. A message to a job nobody is working on waits for that job's next task, and the agent that sent it is told so. Managers get each message as a new turn, as before (R22). There is no shared message board: in Anthropic's [multi-agent governance](https://www.anthropic.com/research/multi-agent-governance) tests, agents that shared one copied each other's wrong conclusions. | Decided |
| R46 | The system makes job addresses | An agent names a piece of work so that people can read it; the code adds a random ending, so no two jobs of a request ever share an address. Assigning a task starts a new job, with its own session and mailbox, unless the manager gives the address of a job it started, which then goes on with its memory. Handing a scope to a manager always starts a new one. Agents never make up an address: the tool returns it, every report carries it, and each turn shows the manager the jobs it started and which are still open. An address that names no job is an error. After a crash the manager is told that its turn is a repeat, so that it checks those jobs before it assigns work again; in rare cases the same task can still start twice. | Decided |

### G4 Runs at scale and persists

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| R1 | Two-tier fleet: each agent is persistent or ephemeral | The user deploys each role once (image plus deployment); agents never deploy agents. The user decides for each agent whether it is persistent or ephemeral; by default managers are persistent and workers are ephemeral (decided Dec 17). Persistent means always on and keeping their session. Persistent agents run continuously but stay light (no model calls while idle), save their session regularly, and resume from it after a restart (R32). Ephemeral roles scale to zero when idle and get copies when tasks wait (R18, R20). Anything that must outlive a copy is written to a defined store. | Decided |
| R8 | Highly persistent multi-agent (HPMA) | Hundreds to thousands of agents run concurrently at peak on independent work without conflicting writes. Managers are always on by default (R1) and keep their session for weeks, and the department's goals and state survive restarts (R32). | Decided |
| R20 | Per-role copies and one task at a time | Each role has a min and max copies setting in the Helm values.yaml, defaulting to 1 copy per role for personal use. Ephemeral roles scale to zero; persistent roles, such as the manager by default, stay on (R1). Max copies = 1 makes a role synchronous (for example a role that must never run twice at once). Each runner pulls one task at a time, and pulling is atomic so two copies never get the same task. An idle ephemeral role has a cold start of seconds to a minute. | Decided |
| R32 | Agents keep their session across runs | Each agent's working context persists between runs, keyed to the job it belongs to, so when called again for that job it picks up where it left off. Sessions are saved and loaded through a pluggable session store adapter, keyed by request/scope/agent. The central database (R48) keeps them. The scope lock (R22) stops two copies from loading the same session. An always-on manager saves its session after every message it handles. | Decided |
| R36 | Observability | Runners publish an events topic (started, done, blocked, failed, cost), and a status command shows it. A web dashboard UI is planned for phase 2. OpenTelemetry export is optional. | Decided |
| R44 | Backups and long-term history | Losing a disk or a server does not lose the department's open work or its agents' sessions. The user can look back at past work, such as what each request did and what it cost, for as long as they choose to keep it. | Open |
| R48 | One central record of all work | Added Dec 18. One Postgres database records every request, team, job and task: its status, who has it, what it cost, and when it started and ended. A team is a manager and the jobs it started. VD's code writes these records as things happen, so they never depend on an agent remembering to report. The user and the managers can look them up while work runs and after it is finished, for example to see which workers are busy or stuck. The database also keeps the scope locks (R22), the agents' sessions (R32) and which request a conversation belongs to (R47). A copy that has lost its lock cannot change the records. NATS still carries every message (R11) and holds no other lasting state; code and plans stay in git. After a crash, the messages and the records come to agree again without a person's help. Local runs use Postgres too, so what people test is what they deploy. Agents never see the database password. | Decided |

### G5 Safe and affordable to run

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| R4 | Affordable for personal use | One person can build, test and run a small department for personal projects or for fun, locally or on a minimal cloud setup, at hobby-level cost, not thousands per month. Idle agents scale to zero, each agent's model is configurable (so cheaper models are an option), and spend caps stop runaway costs. Larger deployments cost more as usage grows. | Decided |
| R7 | Secure deployment and communication | Each agent has its own identity and least-privilege access by role. Secrets stay out of packages. Traffic is encrypted and every action is audit-logged. | Proposed |
| R43 | Agents use keys without seeing them | An agent can use the services its keys give access to, but never sees the keys themselves. If someone tricks an agent, it has no real key to leak. This follows [vaults in Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/vaults). | Open |

### G6 Works with the channels people already use

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| R6 | Deploy from any platform | The same package deploys to Codex, Claude Code, Slack and others through thin adapters. Adapters are the only platform-specific code. | Proposed |
| R31 | Channel entry and credentials | Each connected channel names its entry manager, and its messages go straight to that manager. The library reuses the user's existing registry, cluster and cloud logins, and channel tokens are the only new secret it asks for. Every channel adapter follows one contract: a channel message becomes a bus task for the target manager, and replies go back to the channel. Slack comes first, and other channels are added one at a time. Each adapter is configured in project.yaml (adapter, target manager, and credentials from a Kubernetes secret). | Decided |
| R47 | Follow up in the same conversation | Added Dec 18. A person can follow up on a request by writing in the same conversation, without knowing its ID or which agent to talk to. VD remembers which request a conversation belongs to, and sends the message to that request's entry manager. A new conversation starts a new request. In Slack, a thread is a conversation. Following up also works once the request is finished: the same manager takes it up again and remembers the earlier work. Restarting the client, the channel adapter or an agent does not break the link. A follow-up is never lost silently: if it cannot be delivered, the person is told. | Open |

## 6. Alternatives considered

**\[restated\]** from chat decisions (Dec 5–8).

| Alternative | Decision | Why |
| --- | --- | --- |
| Library deploys for users (like Wix) | Rejected | Users deploy to canonical locations themselves; the library generates files (R16). |
| Orchestration templates | Removed | Orchestration lives in each manager's file; sharing means sharing a folder of agents. |
| Docker Compose | Dropped | Kubernetes via Helm is the only target; local runs use kind or minikube (R16). |
| One system architect per scope | Replaced | Design is a skill (system-design) that a manager or worker uses when the work needs one (R9). Since Dec 14 one architect per project makes the decisions that later work must follow (R38). |
| Separate project planner role | Merged | The manager plans and runs. |
| Hub and spoke: only the manager talks to humans and other agents | Replaced | Any agent can message any agent or a human (R2, R11). |
| One plan per request | Replaced | One plan per manager (R12). |
| Hierarchy enforcement in the core | Left out | Hierarchy is the user's choice; optional relationships only (R24). |
| Agents modelled on job titles (system architect, developer, QA, reviewer) | Replaced | Agents are split by capability, and know-how is skills (R9). Fixed specialist roles cost more without better results (Anthropic's [Unhobbling agent harnesses](https://claude.dev/blog/unhobbling-agent-harnesses/) (Dec 2026)). |
| Mandatory delegation: the manager never does the work itself | Replaced | The manager does small work itself and hands off when it pays (R22). |
| A fixed review step on every change | Replaced | A review is a success criterion when it is worth its cost (R33). Since Dec 14 the check against the architecture is the one fixed review (R38). |
| The architect shapes every change | Rejected | Every manager would wait on one agent. The manager calls the architect only when the record has a gap (R38). |
| The architect defines best practice for each project | Rejected | Each session would bring its own definition. One written standard covers every project (R38). |
| Only a convention stops other agents editing the architecture record | Rejected | An agent could change a rule so that its own code passes. The system refuses the change (R38). |
| A first-principles recipe in every manager's prompt | Replaced | An opt-in skill (R34). |
| Manager as an ordinary sample role | Rejected | Core requirements already assumed a manager; making it a required core role removes the ambiguity (R22, R24). |
| Shared repos volume | Rejected | Each agent clones the repos it needs fresh for every task (R15). |
| Sessions in an object storage bucket | Replaced | The central database keeps them next to the records and locks, so there is one place to back up (R32, R48, decided Dec 18). |
| One commons repo that every skill and MCP server comes from | Replaced | It made people learn what a commons is and set one up. A skill is now a folder or a link to any repo, as in Claude's [ant apply](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/apply), and a shared repo is just one place to link to (R10, decided Dec 17). |
| Fetch skills at every task start in the cluster | Replaced | Build copies them into the images: reproducible, no GitHub dependency at runtime, no tokens in pods (R10). |
| Claude Code plugin seed (CLAUDE_CODE_PLUGIN_SEED_DIR) for skills in images | Not needed | It works only with Claude Code; build copies the skill folders instead (R10). |
| A web MCP server (an MCP fetch server) | Removed | The Agent SDK has WebFetch and WebSearch built in; an agent opts in with `web: true` (R10). |
| Skills served over MCP | Deferred | Fits skills that differ per user; ours are shared, and the Agent SDK cannot load skills from an MCP server yet (R10). |
| Merge generate into build | Rejected | build (images) and generate (deploy files) stay separate (R18). |

## 7. Risks and mitigations

- **Ephemeral plus cross-managing needs external state.** A manager cannot track workers that vanish unless task status and artifacts live in a store outside the agents.
- **Parallelism multiplies spend.** Fan-out of ten agents is roughly ten times the token cost, so budgets must be enforced by the platform, not trusted to the agents.
- **Cross-platform parity pulls toward the lowest common denominator.** Decide the required capability set before writing adapters.
- **Agent-to-agent messages are an injection vector.** One compromised or manipulated agent can steer the others, so messages from peers count as untrusted input.
- **Persistence costs money continuously.** HPMA means highly persistent: swarms that coordinate for weeks under AI managers. Only managers and long projects stay up; one-off work goes to ephemeral workers they spawn.
- **Daily distribution of locally run code is the largest supply-chain risk.** A local MCP runs with the machine's privileges, so one bad daily update reaches every endpoint that pulls it. R10 limits this: exact pins (commits and package versions), upgrades only when the user asks, and MCPs that run inside each agent's own container. Signing, scanning in CI and staged rollout are future possibilities.

## 8. Unresolved questions

### Per requirement

| ID | Open point |
| --- | --- |
| R2 | How does a human reach a specific agent through a channel? |
| R4 | What dollar target counts as hobby-level for a small department? |
| R5 | What goes in the package versus the environment? |
| R6 | Which capabilities are mandatory on every platform and which are best-effort? |
| R7 | What is the trust boundary between agents and between platforms? |
| R13 | What else belongs in the project file? |
| R17 | ~~How are versions assigned?~~ Decided Dec 10: the department's git commit, with `-dirty` for uncommitted changes, then the library version and a hash of the library, so a library upgrade gives new tags. The lock file (R10) is in the department's git commit, so upgraded skills give new tags too; `--version` replaces the whole version. |
| R18 | ~~Does the Terraform sample (R19) install KEDA?~~ Decided Dec 10: yes, both samples install it with Helm. |
| R19 | Who maintains the samples as cloud services change? |
| R38 | The design is in [Design](design.md), under Not built yet. Still open: what the standard says (to be drafted with the person, then fixed); the exact shape of the record; how the system refuses record changes from other agents, since all agents share one GitHub token today; how the automatic checks, which live in the code repos, are protected the same way. |
| R39 | How often does the job run, and what starts it? The rest of the design is in [Design](design.md), under Not built yet. |
| R42 | How is network access limited? |
| R43 | When is this worth adding, and which keys does it cover? Until then, an agent can see the keys it is given. |
| R44 | When is this worth adding, and how long is history kept by default? ~~Should the history live in a database such as Postgres?~~ Decided Dec 18: yes (R48), as [self-hosted Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/self-hosted) does for its agents, sessions and session history. Until then, the cloud setup keeps open work and sessions on one disk with no backup, and events, costs included, are deleted after 7 days. |
| R47 | What counts as the same conversation in the terminal, for example the last request sent from that folder? How long after it finished can a request be taken up again? Until then, `vd ask` forgets the request when it ends, the person has to type the job address into `vd reply`, and a reply to a finished request is reported as sent although no agent reads it. |
| R48 | How is the database password kept from agents? They run shell commands in the same container, as the same user, as the code that uses the database, so they can read every key that container is given. NATS has no password today, so an agent's shell can also reach every message, lock and session there: the answer has to cover both. How does a local Postgres start without extra setup (R4)? Until then, NATS keeps the locks, sessions and one record per manager job; workers have no record. |

### Cross-cutting

- What dollar ceiling applies at peak, when hundreds of agents run at once?
- Where do humans approve actions, and which actions require it?
- Which platforms come first?
- What data will agents touch, and does any of it have residency or compliance limits?
- How do peer managers coordinate on work that crosses services?

### Surfaced by the restructure

- R5–R7 still carry early proposed acceptance criteria. Confirm or change them.

## 9. Future possibilities

**\[restated\]** from parked items; none are commitments.

- An optional hierarchy enforcement layer (org tree in the project file, bus permissions).
- Other deploy targets beyond Helm (R16).
- Signed skills that the build verifies, scanning in CI and staged rollout of skill updates (R10).
- A hosted gateway for MCP servers, for a log of every call and short-lived credentials per agent (R10).
- Parked Dec 6: a "Department spec" section, developer-experience trims (agents folder is the list, default manager, soul.md frontmatter, built-in adapters, init/validate) and UX ideas (hire/job-description language, init wizard, catalog, status view).

## Sources for this structure

- [Design Docs at Google](https://www.industrialempathy.com/posts/design-docs-at-google/), Malte Ubl
- [Kubernetes KEP-5241](https://www.kubernetes.dev/resources/keps/5241/), an example of the KEP format
- [Rust RFC template](https://raw.githubusercontent.com/rust-lang/rfcs/master/0000-template.md)
- [Oxide RFD 1: Requests for Discussion](https://oxide.computer/blog/rfd-1-requests-for-discussion)
- [Working Backwards](https://www.allthingsdistributed.com/2006/11/working_backwards.html), Werner Vogels
