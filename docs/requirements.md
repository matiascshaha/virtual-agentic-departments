# Virtual Department: Requirements

> This file is the source of truth: change the docs here, through pull requests. The [Claude Doc](https://claude.ai/artifact/SK4hY8PJS9qh9PNBWVKkeT) it started from is no longer updated. See also [Design](design.md) and [Reviewer requirements and design](reviewer/).

## 1. Summary

A virtual department runs agents in parallel on a shared budget. Managers keep work moving across restarts. Workers can start on demand. Section 5 defines the expected behavior. Follow a decision ID to see the implementation choice and its rationale in [Design decisions](design.md#design-decisions).

Tags: **\[placeholder\]** = proposed wording to replace; **\[restated\]** = taken from chat decisions, to confirm. Requirement IDs (R1–R37) are unchanged; R38 and R39 were added Dec 14, R40 on Dec 15, R41 and R42 on Dec 17, R43 to R49 on Dec 18, R50 and R51 on Dec 19, R52 to R54 on Dec 20, R55 to R58 on Dec 21, R59 and R60 on Dec 22.

## 2. Motivation and user story

**Motivation.** I want to offload all or most of a software development workflow to agents: build a product, then keep adding features on top of it, with as little manual work as possible. Today's agent harnesses can already do much of this. A virtual department streamlines it further:

- **More agents, more parallelism:** many specialized agents work at once instead of one assistant at a time.
- **Agents talk to each other:** they hand off, ask and review directly, the way a team does.
- **Powerful, packaged environments:** each agent is deployed with its own tools and MCPs, in a server image that reproduces the same environment every time.
- **Isolation keeps context small:** each agent sees only its own job, which avoids context bloat.

**User story.** I describe a product or feature in Slack. A manager plans it, splits the work across agents running in parallel, and builds, tests, reviews and iterates on its own until the result is really good, then ships it. Every change to a GitHub repo goes through a pull request that the PR bot reviews, and I am asked only when the risk calls for a person (R40). I step in only for decisions.

## 3. Goals

Each requirement belongs to one goal. The IDs stay stable when requirements move.

| ID | Goal | Requirements under it |
| --- | --- | --- |
| G1 | Users focus on agents, not infrastructure | R16–R19, R25–R30, R56 |
| G2 | Users define their own agents and orchestration | R5, R9, R10, R21, R22, R24, R34, R41, R42 |
| G3 | Agents work together as a department | R2, R3, R11–R15, R23, R33, R35, R37, R38, R39, R40, R45, R46, R49, R50, R51, R52, R53, R55, R59, R60 |
| G4 | Runs at scale and persists | R1, R8, R20, R32, R36, R44, R48 |
| G5 | Safe and affordable to run | R4, R7, R43, R54, R58 |
| G6 | Works with the channels people already use | R6, R31, R47, R57 |

## 4. Non-goals

**\[restated\]** from decisions already made. None are new.

- Generating deployment files never applies them. Deployment requires an explicit user action (R16, R18).
- Agents never deploy agents (R1).
- Separate orchestration templates are out of scope (R25).
- Hierarchy depth is not core. The manager role is required (R22), but the number of levels and the choice of workers are up to the user.
- The library never handles registry credentials (R17).
- Terraform samples are not part of the library (R19).
- Docker Compose is not supported. Kubernetes via Helm is the only target, including local runs on kind or minikube (R16).

## 5. Requirements

**Decided** means the intended behavior is agreed. **Proposed** criteria await confirmation. **Open** means a choice remains unresolved. Status describes agreement on the requirement. See [open questions and gaps](#8-unresolved-questions) for missing test conditions and differences from today's implementation. Interface names and limits remain here when users rely on them.

### G1 Users focus on agents, not infrastructure

| ID | Requirement | Acceptance criteria | Status | Decisions |
| --- | --- | --- | --- | --- |
| R16 | <a name="r16"></a>Generate deployment files without changing the cluster | `generate` reads `department.yaml` and the `agents/` folder and produces one ready-to-run Helm chart for a valid department. The chart includes the bus, one-time topic setup, managers, all configured agents with their names and bus addresses, and channel adapters. Users supply secrets and can apply the chart independently. Generation alone makes no changes to a cluster. Kubernetes is the only deployment target. Local runs use a local cluster such as kind or minikube. | Decided | [D06](design.md#d06), [D07](design.md#d07) |
| R17 | <a name="r17"></a>Build and publish versioned agent images | Each image contains the agent definition and its configured environment. Users set a default registry once and can override it with `push --registry`. Published names follow `<registry>/<project>-<agent>:<version>`. Publishing uses the existing Docker login and never asks the user for registry credentials. | Decided | [D09](design.md#d09), [D10](design.md#d10) |
| R18 | <a name="r18"></a>Build, publish and deploy independently | Users can run `build` for images, `push` for publication, `generate` for the chart and `deploy` to apply it. `ship` combines build, push and deploy. For a prepared cluster the user supplies only the registry and target cluster. The chart configures each role to scale with its queue within R20 limits. Both in-cluster and managed messaging are in scope (R11). | Decided | [D06](design.md#d06), [D08](design.md#d08), [D11](design.md#d11) |
| R19 | <a name="r19"></a>Provision sample infrastructure on GCP and AWS | Each separately labeled Terraform sample provisions a cluster, registry, messaging, autoscaling and database in one `terraform apply`. The target includes managed messaging. The current fallback is recorded in the design. | Decided | [D07](design.md#d07), [D11](design.md#d11) |
| R25 | <a name="r25"></a>Define each agent once | Every agent has one `agents/<name>.md` with a YAML header for name, purpose, accepted inputs and configuration, followed by its system prompt. The filename matches the agent name. Names are unique within a department. | Decided | [D12](design.md#d12) |
| R26 | <a name="r26"></a>Reject invalid configurations before deployment | Validation checks agent definitions, unique names, the required manager, deployment settings and references to routes, relationships, entry agents and repos. Any validation error stops both build and deployment. | Decided | [D13](design.md#d13), [D61](design.md#d61) |
| R27 | <a name="r27"></a>Derive names and addresses automatically | Given the same department and agent names, VD derives consistent image, topic, mailbox and deployment names. Users do not enter addresses manually. | Decided | [D09](design.md#d09), [D61](design.md#d61) |
| R28 | <a name="r28"></a>Give all agents the same directory | The build produces one read-only registry from the agent definitions and optional relationships. Every agent reads the same copy. Agent data is never written anywhere else (R24). | Decided | [D13](design.md#d13) |
| R29 | <a name="r29"></a>Discover agents and enforce messaging permissions | Every agent can list and describe available agents and send messages. An attempt to contact a target outside the configured relationships is refused. | Decided | [D13](design.md#d13), [D14](design.md#d14) |
| R30 | <a name="r30"></a>Initialize a working department | Running `init` creates a department with a manager and one general worker. Users can add review, testing and design skills without defining new roles. | Decided | [D12](design.md#d12), [D16](design.md#d16), [D61](design.md#d61) |
| R56 | <a name="r56"></a>Serve multiple isolated projects from one department | A department can add projects without rebuilding, redeploying or interrupting other projects. Each project has separate repos, requests, records and decision history. Work cannot change another project's repos or include its context. The entry manager starts a project on the first request from an unmapped Slack workspace. If GitHub access is missing, it replies with setup steps, waits and resumes automatically without a repeated request. A mapped workspace always uses its existing project. | Decided | [D40](design.md#d40), [D41](design.md#d41), [D42](design.md#d42), [D43](design.md#d43), [D44](design.md#d44), [D46](design.md#d46) |

### G2 Users define their own agents and orchestration

| ID | Requirement | Acceptance criteria | Status | Decisions |
| --- | --- | --- | --- | --- |
| R5 | <a name="r5"></a>Reproduce an agent from a versioned package | Given the same package version on two supported platforms, compare the effective role, skills, MCP servers, model and limits. Each value must match. | Proposed | [D10](design.md#d10), [D26](design.md#d26), [D60](design.md#d60) |
| R9 | <a name="r9"></a>Reuse expertise across roles | A user can add testing, review or design know-how to an existing agent as a skill without creating another role. Separate roles follow R41. | Decided | [D12](design.md#d12), [D15](design.md#d15), [D20](design.md#d20), [D29](design.md#d29) |
| R41 | <a name="r41"></a>Justify each additional agent role | For every additional role, identify at least one distinct need for installed tools, access rights, model, budget, continuous availability or single-copy execution. Reuse a skill for know-how and an MCP server for a service connection when no such need exists. | Decided | [D15](design.md#d15), [D20](design.md#d20) |
| R42 | <a name="r42"></a>Configure environments, agents and sessions separately | Two agents can share installed packages and network policy while keeping separate versioned prompts, models, tools, MCP servers and skills. Each has access only to its own declared capabilities. Each session runs in isolation. An always-on agent can handle successive jobs in its existing environment (R1). | Open | [D09](design.md#d09), [D60](design.md#d60) |
| R10 | <a name="r10"></a>Load declared skills and services reproducibly | An agent can use local skill folders or GitHub folders in the open `SKILL.md` format. Linked skills keep the same commit until an explicit upgrade. Each MCP server uses an exact package version, a Git commit or an owner-operated endpoint. Secrets come from the environment and stay out of repos. A deployed agent can load its packaged skills and servers without GitHub access or a download token. Local servers have only their agent's access. Web search and fetch require explicit opt-in. | Decided | [D10](design.md#d10), [D25](design.md#d25), [D26](design.md#d26), [D27](design.md#d27), [D28](design.md#d28), [D38](design.md#d38) |
| R21 | <a name="r21"></a>Route completed results deterministically | The same configuration and result always select the same destination. A matching rule sends the result to its configured target. Otherwise the result goes to the task's reply address. The manager still chooses how to split and assign work (R3). | Decided | [D52](design.md#d52) |
| R22 | <a name="r22"></a>Assign one owner to each manager scope | Each department has a required top-level manager role, always on by default. Multiple copies may handle distinct scopes. Only one copy at a time may save progress for a scope. After an owner fails, another copy can resume it and the former owner cannot save stale work. The manager plans, receives failures, checks success criteria (R33) and reports to the person. It may handle small tasks itself, delegate independent pieces to workers, assign sub-scopes to other managers and coordinate across services with peers. The author tests its own piece (R59). Managers never merge to GitHub main (R40). Users can customize the default worker and add roles under R41. | Decided | [D01](design.md#d01), [D02](design.md#d02), [D16](design.md#d16), [D17](design.md#d17), [D18](design.md#d18), [D31](design.md#d31) |
| R24 | <a name="r24"></a>Define agents and messaging permissions once | Every agent can discover the available agents, their purposes and capabilities. With no restrictions, any agent can message any other. With a relationship list, only permitted targets receive messages. Managers are required (R22). Users choose the remaining roles and hierarchy. | Decided (met by R28) | [D13](design.md#d13), [D14](design.md#d14), [D16](design.md#d16) |
| R34 | <a name="r34"></a>Offer first-principles reasoning as an option | Users can enable a skill that states the goal, lists hard constraints and facts, questions assumptions and builds a solution from them. The sample department leaves it disabled. | Decided | [D24](design.md#d24) |

### G3 Agents work together as a department

| ID | Requirement | Acceptance criteria | Status | Decisions |
| --- | --- | --- | --- | --- |
| R2 | <a name="r2"></a>Exchange messages across a team | Any agent can contact another permitted agent or a person through a channel. Only managers accept new requests from channels (R31). Multiple entry managers can coexist. Across a chain of handoffs, replies and done or blocked reports reach the agent that initiated each step, including after a change of owner. Apply R21 routing and R24 permissions. | Decided | [D04](design.md#d04), [D14](design.md#d14), [D52](design.md#d52), [D59](design.md#d59) |
| R3 | <a name="r3"></a>Delegate work within configured limits | During a request a manager can assign a scope, specification and parent to any deployed role, including another manager. Multiple copies can work on different tasks concurrently. Undeployed roles cannot receive work. Each child reports done or blocked to its parent, which escalates only as needed. The entry manager distributes work across services. By default the hierarchy is at most three levels deep and each manager can have at most ten jobs awaiting a report. Users can configure both limits. | Decided | [D16](design.md#d16), [D17](design.md#d17), [D18](design.md#d18), [D52](design.md#d52), [D53](design.md#d53) |
| R11 | <a name="r11"></a>Deliver messages independently of the transport | Agents and channel adapters exchange messages and references to work. Recipients can retrieve the referenced specs, code and tests separately. Replacing the messaging backend leaves the permitted destinations, result routing and content of delivered messages unchanged. | Decided | [D04](design.md#d04) |
| R12 | <a name="r12"></a>Resume each scope from its plan | Each scope has one plan that only its owning manager can update. It lists each step, owner, status and dependencies. Workers report done or blocked. The manager chooses which step runs next and can resume from the saved plan after a restart. Users maintain no separate task board. | Decided | [D17](design.md#d17), [D19](design.md#d19), [D29](design.md#d29), [D57](design.md#d57) |
| R13 | <a name="r13"></a>Configure a team independently of its projects | One `department.yaml` defines the agents, routes, optional relationships, limits, review rules and channels for every project. It names no project and no repo. VD keeps project names and repo lists in the work records (R48). Adding a project or repo requires no file edit. Managers use those records to select repos for each task. Deployment settings can change independently. | Decided | [D13](design.md#d13), [D40](design.md#d40) |
| R14 | <a name="r14"></a>Separate task files from private project context | Each task has its own working copies of assigned repos and a separate branch for each piece. Each project starts with its own private context repo. A manager can locate a scope's plan beside its request requirements and specs. A conflicting plan update is rejected. | Decided | [D05](design.md#d05), [D19](design.md#d19), [D48](design.md#d48), [D57](design.md#d57) |
| R15 | <a name="r15"></a>Limit each task to its assigned repos | The manager selects repos from the current project's list. At task start the agent receives clean copies of exactly those repos and the project's shared library, if any. The same agent can receive a different selection on its next task. Available pre-commit formatting and lint checks run on changed files. Hook setup failure must leave the workspace usable and a failing hook must not discard work. Mandatory checks still follow R53. | Decided | [D05](design.md#d05), [D34](design.md#d34), [D41](design.md#d41) |
| R23 | <a name="r23"></a>Hand off and integrate work safely | Every agent joining a piece of work must first read the manager's plan, which lists the team, specs, branches, status and PRs. The agent can then retrieve the current changes to continue or review them. Managers assign separate files for parallel work. Whoever finishes second must bring their branch up to date with main. Authors push branches, open PRs, answer comments and resolve conflicts. GitHub main requires an up-to-date branch, passing checks and a pull request. Nobody may force-push to main. R40 governs merging and R54 governs access. | Decided | [D05](design.md#d05), [D19](design.md#d19), [D33](design.md#d33), [D47](design.md#d47) |
| R49 | <a name="r49"></a>Coordinate active and dependent jobs | Agents can look up who owns work in the same request and message them directly. Only a manager can broadcast to its currently open jobs. Lasting decisions appear in the plan for later workers. A dependent task starts only after its prerequisite succeeds, without reserving a waiting worker. Code dependencies require a merge to main. A blocked prerequisite leaves the task unstarted and notifies the manager. A manager can request completion notices for another manager's job in the same request. | Decided | [D53](design.md#d53), [D54](design.md#d54) |
| R33 | <a name="r33"></a>Verify success before closing work | The entry manager sets request criteria. Each manager lists scope criteria in its plan and includes task criteria in each assignment. Every criterion is a command that must pass or a statement the reviewer can check. Before reporting success the manager confirms the applicable tests, checks, code review (R50), PR review (R40) and merge to main. When a configured round or spend limit stops the work, the manager reports the unmet criteria. | Decided | [D30](design.md#d30), [D54](design.md#d54) |
| R35 | <a name="r35"></a>Recover failed work and escalate unresolved errors | Retry transient infrastructure and service errors without losing or duplicating work. Resume crashed tasks from saved progress and stop stalled or looping tasks. Defaults are three retries with backoff, a 30-minute task timeout configurable by role and a checkpoint after every model turn. Remaining failures go to the assigning manager with attempts, errors and a suggested next step. The manager can retry with feedback, reassign, split or escalate. Involve the user only for decisions or exhausted limits. | Decided | [D51](design.md#d51), [D62](design.md#d62) |
| R37 | <a name="r37"></a>Share common logic across services | Each project identifies its shared library. The manager or worker designing the work defines its structure and scope. Managers check it before assigning work and workers before coding. Logic needed by multiple services or repos has one implementation in that library. Consumers pin its version. Reviews reject duplicate implementations. | Decided | [D40](design.md#d40) |
| R38 | <a name="r38"></a>Keep project conventions consistent across changes | Agents follow the common standard, repo instructions (R55) and recorded decisions across infrastructure, APIs, folders and functions. Agents cannot change the common standard. Before work starts the manager decides conventions shared across pieces. Workers decide local matters and ask their manager about shared ones. Repo instructions preserve each convention and human correction. Changing a decision requires a recorded reason. Only the person can revise their corrections. Checks and review block new violations and report existing ones. | Open | [D20](design.md#d20), [D21](design.md#d21), [D22](design.md#d22), [D23](design.md#d23), [D56](design.md#d56), [D63](design.md#d63) |
| R39 | <a name="r39"></a>Maintain each project repo nightly | Every night the department requests a whole-repo cleanup for every project repo. Each cleanup job has its own schedule and opens at most one PR per repo each night. While a job's previous request is open, it skips the night. After downtime, missed nights produce one catch-up request per job. The agents do not watch the clock. Cleanup removes duplicated code and obsolete code marked for removal, reports differences between written architecture and code, and respects human corrections. Changes follow normal review. Results go to Slack. No per-repo job or Claude credential on GitHub is required. | Decided | [D56](design.md#d56) |
| R40 | <a name="r40"></a>Require independent review and approval before merging | Every change to GitHub main goes through a pull request reviewed by the PR bot. The risk tier sets the number of required human approvals. Only the bot merges, automatically for low risk or after required approvals and checks pass. VD opens PRs and addresses findings. This gate is separate from the earlier code review (R50). See [reviewer requirements](reviewer/requirements.md). | Decided | [D32](design.md#d32), [D48](design.md#d48), [D55](design.md#d55) |
| R45 | <a name="r45"></a>Deliver messages during active work | A worker receives a message after its next tool call or before finishing if it makes no further calls. Delivery never interrupts a step. If the run fails or the copy crashes, the next attempt receives the message again. A message to a finished worker starts its next task (R47). A manager receives each message as a new turn. | Decided | [D52](design.md#d52), [D53](design.md#d53) |
| R46 | <a name="r46"></a>Identify agents and resume the intended one | VD assigns and returns an ID for each new agent. Reports carry that ID. Labels cannot select an agent, and unknown IDs produce an error. A task starts a new agent with independent memory and messages unless the assigning manager specifies an agent it previously started. That agent resumes its session. Delegating a manager scope always starts a new agent. Each turn shows the manager its children and outstanding jobs. After a crash the repeated turn is identified so the manager can check existing jobs before assigning again. | Decided | [D52](design.md#d52) |
| R50 | <a name="r50"></a>Review each change before its pull request | Every worker or manager change receives an independent, read-only review of the task, plan and diff without the author's reasoning. Only unmet plan items and substantive quality defects, including R37 and R38 violations, block the change. Each blocking finding includes evidence. Minor suggestions and formatting do not block this review. The author receives feedback in the same task and fixes the change. After three unsuccessful rounds the manager decides what to do next. Edits after a pass require review of the new changes. R40 governs merge safety. | Decided | [D21](design.md#d21), [D30](design.md#d30), [D31](design.md#d31), [D35](design.md#d35), [D63](design.md#d63) |
| R51 | <a name="r51"></a>Deliver independently mergeable changes | The manager splits work into pieces that can each merge without breaking main. Each piece starts from the latest main on its own branch. Its author opens a separate PR once the piece passes R53 and R50. Each piece reaches main as soon as it is ready under R40, without waiting for the rest of the request. The manager never merges. Unfinished features stay hidden. The original author resumes with its saved context to fix findings and conflicts, even after it finished. The manager is notified when a piece merges or stalls. It verifies the combined result on main against the request before declaring success. | Decided | [D32](design.md#d32), [D33](design.md#d33), [D54](design.md#d54), [D55](design.md#d55) |
| R52 | <a name="r52"></a>Create and discover project repos | When planned work needs a repo that does not exist, the manager planning that work must create it without asking a person and notify VD to record it under the project (R48). The name must describe the repo's purpose and be unique within the project. Only managers can create repos for the team. Every new repo receives the standard project setup. Before the next task starts, all repos in the project's organization are available without a rebuild or redeploy, even if creation went unreported. A person can add an existing repo by transferring it into the organization without running a VD command. Its manager adds only missing setup through a PR. Only people may delete, rename or archive repos. | Decided | [D37](design.md#d37), [D38](design.md#d38), [D39](design.md#d39), [D40](design.md#d40) |
| R53 | <a name="r53"></a>Enforce repo checks for every model | Before reporting work done, run lint, tests and build for every changed repo regardless of provider, agent actions or department settings. Use the repo's check definition from main. If absent, run the proposed definition and report that fallback. If neither exists, mark the repo unchecked. Report each check and outcome. Return failure output to the author. After three unsuccessful attempts report the work as blocked to its manager. | Decided | [D21](design.md#d21), [D34](design.md#d34), [D35](design.md#d35), [D36](design.md#d36) |
| R55 | <a name="r55"></a>Agents follow each repo's own instructions | While an agent works in a repo, it follows that repo's CLAUDE.md, or its AGENTS.md when it has no CLAUDE.md. A subfolder's own file counts too. A repo the agent does not touch adds nothing to its context. This works the same with every model provider. | Decided | [D21](design.md#d21), [D22](design.md#d22), [D34](design.md#d34), [D35](design.md#d35), [D63](design.md#d63) |
| R59 | <a name="r59"></a>Specify test cases before assigning work | Before assignment the manager lists inputs or events and expected outcomes for each piece in its plan, covering the request, project requirements, refusals, failures and cross-piece cases. For a change without behavioral impact the plan says so. The author writes tests and adds missing cases. Review blocks a change if a planned case lacks a test that would detect failure. Cross-piece cases must pass on main before the manager reports success. | Decided | [D18](design.md#d18), [D29](design.md#d29) |
| R60 | <a name="r60"></a>Maintain one behavior specification per project | One `requirements.md` covers all project repos. Managers record human requests before planning, remove them if dropped and check for conflicts with earlier requirements. A person resolves conflicts between their requests. Workers report new behavior rules to the manager for inclusion. Each requirement identifies a human or agent source. Agent decisions cannot override the person's requirements. Later sessions use the recorded intent even when current behavior differs. | Decided | [D23](design.md#d23), [D57](design.md#d57) |

### G4 Runs at scale and persists

| ID | Requirement | Acceptance criteria | Status | Decisions |
| --- | --- | --- | --- | --- |
| R1 | <a name="r1"></a>Control each role's lifetime | Users deploy each role once and choose persistent or ephemeral operation. Agents cannot deploy other agents. Managers default to persistent and workers to ephemeral. Persistent roles make no model calls while idle and resume after restart (R32). Ephemeral roles scale to zero when idle and start copies for queued work. Required state survives replacement of a copy. | Decided | [D51](design.md#d51), [D60](design.md#d60) |
| R8 | <a name="r8"></a>Sustain concurrent work across restarts | At the intended peak of hundreds to thousands of concurrent agents, independent work proceeds without conflicting writes. Managers retain their session for weeks. Restarts preserve goals and progress. Section 8 identifies the missing benchmark parameters. | Decided | [D51](design.md#d51) |
| R20 | <a name="r20"></a>Bound concurrency for each role | Users set minimum and maximum copies per role. The personal default is one active copy per role. Persistent roles remain available. Ephemeral roles scale to zero when idle. An idle ephemeral role has a cold start of seconds to a minute. Each copy takes one task at a time. Claiming a task is atomic so two copies never get the same task. A one-copy maximum serializes that role's work. | Decided | [D11](design.md#d11), [D51](design.md#d51) |
| R32 | <a name="r32"></a>Resume an agent's saved context | Giving an existing agent more work restores its last saved context by agent ID, even after restart. Different IDs retain separate sessions. Two copies cannot use the same session concurrently. An always-on manager saves its session after every handled message. | Decided | [D01](design.md#d01), [D02](design.md#d02), [D03](design.md#d03) |
| R36 | <a name="r36"></a>Inspect live progress, history and cost | A status command reports active work, outcomes and cost. A read-only local page, also accessible over the user's private network, lists each project's open and recently finished requests, active agents, work needing human input, live team activity and request history. The user can distinguish started, done, blocked and failed work and see its cost. OpenTelemetry export is optional. Authenticated access for a deployed department is planned for phase two. | Decided | [D58](design.md#d58), [D62](design.md#d62) |
| R44 | <a name="r44"></a>Backups and long-term history | Losing a disk or a server does not lose the department's open work or its agents' sessions. The user can look back at past work, such as what each request did and what it cost, for as long as they choose to keep it. | Open | [D03](design.md#d03), [D58](design.md#d58) |
| R48 | <a name="r48"></a>Keep one authoritative history of work | VD records every request, team, job and task as work proceeds, including status, owner, cost and start and end times. A team comprises a manager and the jobs it started. Users and managers can inspect active and completed work without relying on agent reports. Ownership, sessions and conversation links survive restarts. Writes from a former owner are rejected. After a crash, message delivery and recorded progress reconcile without manual repair. The same guarantees apply locally and in deployment. Agents cannot read the database password. | Decided | [D01](design.md#d01), [D03](design.md#d03), [D04](design.md#d04), [D40](design.md#d40), [D58](design.md#d58) |

### G5 Safe and affordable to run

| ID | Requirement | Acceptance criteria | Status | Decisions |
| --- | --- | --- | --- | --- |
| R4 | <a name="r4"></a>Limit personal operating costs | One person can build, test and run a small department locally or on a minimal cloud setup at a hobby budget. Users can select a model per role and cap spending. When the cap is reached, work stops and remaining items are reported (R33). Idle workers scale to zero by default and idle managers make no model calls. Section 8 leaves the dollar target open. | Decided | [D42](design.md#d42), [D51](design.md#d51) |
| R7 | <a name="r7"></a>Authenticate agents and audit access | Each agent has a distinct identity. It can perform only the actions allowed for its role. Packages contain no secrets. Traffic is encrypted and every action has an audit record. | Proposed | [D47](design.md#d47) |
| R43 | <a name="r43"></a>Use credentials without exposing their values | An agent can perform authorized service operations while being unable to read or disclose the underlying credentials, including through its shell. | Open | [D50](design.md#d50) |
| R54 | <a name="r54"></a>Restrict access to the current project's repos | Each project uses a dedicated GitHub organization. Task credentials expire after an hour and are refreshed for longer tasks. With those credentials, reading, changing or creating repos outside the project's organization must fail, including in other projects of the same department. No agent can obtain the master key. VD ignores installations unrelated to its projects. Project code repos are public and project context remains private (R14). Section 8 identifies an open question about public reads. | Decided | [D38](design.md#d38), [D39](design.md#d39), [D43](design.md#d43), [D47](design.md#d47), [D48](design.md#d48), [D49](design.md#d49), [D50](design.md#d50) |
| R58 | <a name="r58"></a>Keep secrets out of public repos | Before VD pushes to a public repo, it checks every commit for keys and passwords regardless of model provider. A finding blocks the entire push and returns the file and line to the author. Public repos must also reject direct agent pushes containing a recognized key. Section 7 describes gaps in detection. | Decided | [D49](design.md#d49) |

### G6 Works with the channels people already use

| ID | Requirement | Acceptance criteria | Status | Decisions |
| --- | --- | --- | --- | --- |
| R6 | <a name="r6"></a>Support the same package across platforms | Run the same package through integrations for Codex, Claude Code and Slack. Verify each required capability on every supported platform. Section 8 leaves the shared capability list open. | Proposed | [D59](design.md#d59) |
| R31 | <a name="r31"></a>Route channel requests and replies | Each connected channel names its entry manager. New requests reach that manager and replies return to the originating conversation. Slack is the first supported channel. Connecting a channel reuses existing registry, cluster and cloud logins. Only the channel token is requested for that connection. | Decided | [D46](design.md#d46), [D59](design.md#d59) |
| R47 | <a name="r47"></a>Resume work in the same conversation | A new conversation starts a request. Replies in the same conversation reach its entry manager with the earlier context, even after completion or a client, adapter or agent restart. No request ID is needed. Slack uses a thread. A terminal uses the latest request from that folder on that computer. A person or agent can start a new agent or address an existing ID. The existing agent resumes with its memory and returns the result to the sender. Its manager hears about a follow-up only if unmerged work remains. If delivery fails, the person is told. | Decided | [D45](design.md#d45), [D55](design.md#d55), [D59](design.md#d59) |
| R57 | <a name="r57"></a>Keep each conversation in one project | Each request belongs to one project. The first reply names it. If asked to work on another project, VD completes only the current project's portion and directs the person to the other project's channel. Each Slack workspace maps permanently to one project. A new workspace connects with one command and no redeploy. In a terminal, a missing `VD_PROJECT` stops the request and lists available projects. Unknown names require confirmation before creation. Restarting or following up preserves the original project (R47). | Open | [D44](design.md#d44), [D45](design.md#d45), [D46](design.md#d46) |

<a name="6-alternatives-considered"></a>

## 6. Design decisions

The [decision table](design.md#design-decisions) records each choice, its rationale and the alternatives considered. Follow an R ID there to return to the acceptance criteria. [Database design](database.md) describes storage and recovery in detail.

## 7. Risks and mitigations

- **Ephemeral plus cross-managing needs external state.** A manager cannot track workers that vanish unless task status and artifacts live in a store outside the agents.
- **Parallelism multiplies spend.** Fan-out of ten agents is roughly ten times the token cost, so budgets must be enforced by the platform, not trusted to the agents.
- **Cross-platform parity pulls toward the lowest common denominator.** Decide the required capability set before writing adapters.
- **Agent-to-agent messages are an injection vector.** One compromised or manipulated agent can steer the others, so messages from peers count as untrusted input.
- **Persistence costs money continuously.** HPMA means highly persistent: swarms that coordinate for weeks under AI managers. Only managers and long projects stay up; one-off work goes to ephemeral workers they spawn.
- **A change can still weaken the tests its checks run (R53).** The check script runs as it is on main, but the tests and settings it uses, such as package.json, come from the change, so a deleted test gets past it. The code review (R50) sees the deletion in the diff, and the PR bot (R40) checks the pull request again.
- **The plan can miss a case (R59).** Then nothing asks for its test. The worker adds cases it finds while building, the code review looks for cases the code gets wrong (R50), and the PR bot looks for bugs again (R40).
- **An agent writes a requirement nobody wanted (R60).** Later sessions would follow it. Each one says that it came from an agent, never overrides the person's, and the person can change it at any time.
- **The code does not do what the requirements say (R60).** The document says what is wanted, so a difference is a gap in the code, not a mistake in the document. The code review compares each change with the plan (R50), whose test cases come from the requirements (R59).
- **A message lands in the wrong project (R57).** Its work would change the wrong project's repos. The first reply names the project, so the person sees a wrong match at once, before anything is merged.
- **A secret can still slip into a public repo (R58).** An agent can push by itself, which skips VD's scan, and GitHub's block misses most plain passwords. The two layers cover most of each other's gaps, and an agent can only leak what its role gives it access to (R7).
- **The GitHub App's master key works for every project (R54).** Whoever has it can change every project's repos. It never reaches an agent's container, and agents get only one-hour keys for one project. The App must be public to be installed on several organizations, so strangers can install it on their own accounts; that gives them no access to the person's, and VD ignores those installations.
- **Agents create repos on their own (R52).** Repos can pile up, and a badly named one confuses every later session. Every new repo starts with the same setup, its name must say what it is for and be unique, and agents never delete one, so a person can always tidy up. A manager's key could still delete one (R54); a person can restore a deleted repo on GitHub for 90 days. They create them only in the project's own GitHub organization (R54), so a mistake never reaches the person's other repos or another project's.
- **Daily distribution of locally run code is the largest supply-chain risk.** A local MCP runs with the machine's privileges, so one bad daily update reaches every endpoint that pulls it. R10 limits this: exact pins (commits and package versions), upgrades only when the user asks, and MCPs that run inside each agent's own container. Signing, scanning in CI and staged rollout are future possibilities.

## 8. Unresolved questions

### Open questions and implementation gaps by requirement

| ID | Question or gap |
| --- | --- |
| [R2](#r2) | Which addressing convention should other channels use for messages to a specific agent? Slack already accepts an ID prefix. |
| [R4](#r4) | What monthly dollar limit, workload, model mix and hosting costs define a small personal deployment? |
| [R5](#r5) | Which settings belong to the package and which belong to the environment? |
| [R6](#r6) | Which capabilities are mandatory on every platform and which are best-effort? |
| [R7](#r7) | Where are the trust boundaries between agents and platforms? Which operations must each role be allowed or denied? |
| [R8](#r8) | What concurrent agent count, duration in weeks, workload and restart schedule constitute the acceptance test? |
| [R13](#r13) | What else belongs in the department definition? The current file still combines team and project settings. |
| [R16](#r16) | Local runs require a Kubernetes cluster. The existing `vd dev-server` and `vd run` commands also support [direct workstation runs](design.md#d07). This path falls outside R16. |
| [R17](#r17) | Should the image naming rule keep the project component or use the department name under R27 when one deployment serves multiple projects? |
| [R19](#r19) | Who maintains the cloud samples as services change? |
| [R20](#r20) | The personal default says one copy per role. The generated chart scales workers from zero to three. Should the personal and cluster defaults differ? |
| [R31](#r31) | Who may start a paid request? Should attached files reach agents? Today anyone who can write to the app can start a request. Slack passes text only and tells the user about omitted files. |
| [R35](#r35) | How should recovery prevent the rare duplicate start reported under R46 when a manager repeats a turn? |
| [R38](#r38) | How should exceptions in repo instructions affect automatic checks? How should checks cover languages beyond Python? How can VD protect recorded decisions and checks while agents share one token? Recording conventions currently depends on agents following instructions. |
| [R39](#r39) | The unused-code cleanup has run once on a real project, without its skill, and the duplicate and written-rules jobs not yet. ~~When should duplicate removal and architecture comparisons be enabled?~~ Decided Dec 24: at once, each on its own schedule. |
| [R40](#r40) | The separate PR bot is pending. A person reviews and merges on GitHub in the meantime. |
| [R42](#r42) | How is network access limited? |
| [R43](#r43) | When should credentials be hidden from agents, and which keys are covered? Today an agent can read keys supplied to its container. |
| [R44](#r44) | When should automated backup and recovery be added? What retention period, recovery time and allowable data loss apply by default? Operators currently manage backups. |
| [R47](#r47) | How long after completion can a request be resumed? For now there is no cutoff in the terminal or Slack. |
| [R48](#r48) | How will VD isolate database and message bus access from agent shells running as the same user? NATS has no password today. Keep real data out of cloud deployments until this is resolved. |
| [R50](#r50) | An unavailable review currently lets work through with a warning. How should that gap against mandatory review be closed? Compare cost and defect findings with manager review on real requests. |
| [R51](#r51) | Who merges outside GitHub? The runner currently merges there after checks and review. Confirm that policy. |
| [R52](#r52) | Which files and rules belong in standard repo setup? What happens outside GitHub? Today agents receive both configured and task-specific repos, and there is one context repo. |
| [R53](#r53) | Worker checks are built. Manager-authored changes still need the same checks. What should block delivery when a repo is reported unchecked? |
| [R54](#r54) | In a cluster, where should VD keep the master key? On one machine, `vd github-token` holds it outside the containers. Does the PR bot need its own App? Does the ban on reading other projects cover public, unauthenticated reads as well as credential scope? Public visibility alone cannot enforce that ban. |
| [R55](#r55) | How should Codex receive all relevant nested instructions? Claude currently receives them for managers, workers and reviewers. |
| [R56](#r56) | How will VD associate an App installation with its project? One department still serves one project with its own database schema. |
| [R57](#r57) | How can a new workspace and its own token be connected without redeploying the department? The current channel configuration supports one Slack workspace. |
| [R58](#r58) | Which scanner and false-positive process should VD use? Test GitHub push protection on a free organization and with App credentials. Who is notified after a leak, and who rotates the credential? |
| [R59](#r59) | What is the test planning skill called and what does it cover? Who writes cross-piece tests? Today the worker chooses cases and plans list only final commands and reviews. |
| [R60](#r60) | How should VD verify that managers record requirements and ask about contradictions? Today these steps rely on instructions. |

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

- An optional hierarchy enforcement layer (org tree in the department file, bus permissions).
- Other deploy targets beyond Helm (R16).
- No GitHub key near agents at all, not even a one-hour one (R43, R54).
- Signed skills that the build verifies, scanning in CI and staged rollout of skill updates (R10).
- A hosted gateway for MCP servers, for a log of every call and short-lived credentials per agent (R10).
- Parked Dec 6: a "Department spec" section, developer-experience trims (agents folder is the list, default manager, soul.md frontmatter, built-in adapters, init/validate) and UX ideas (hire/job-description language, init wizard, catalog, status view).

## Sources for this structure

- [Design Docs at Google](https://www.industrialempathy.com/posts/design-docs-at-google/), Malte Ubl
- [Kubernetes KEP-5241](https://www.kubernetes.dev/resources/keps/5241/), an example of the KEP format
- [Rust RFC template](https://raw.githubusercontent.com/rust-lang/rfcs/master/0000-template.md)
- [Oxide RFD 1: Requests for Discussion](https://oxide.computer/blog/rfd-1-requests-for-discussion)
- [Working Backwards](https://www.allthingsdistributed.com/2006/11/working_backwards.html), Werner Vogels
