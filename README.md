# Virtual Department

**More agents, less of you.** The goal is an agent at every step of building software: requirements, system design,
planning, task management, writing code, testing, code iteration, code reviews, PR reviews, code quality reviews,
vulnerability scans, bug fixes, merging, releases and maintenance. They work in parallel, talk to one another and loop
until the work is done. Agents are in the loop, so you don't have to be.

That only works if you can trust the result, so agents check each other's work. When you correct something once, it
should stay corrected. You stay in for goals, taste, money and anything that can't be undone.

A department of AI agents that plans, builds, reviews and ships software together.
**Managers** own a piece of a request, plan it, split it and see it through.
**Workers** pick up tasks, and each delivers its change through its own pull request. One general worker
does most jobs; add another when a task needs different tools, access or context. The agents
talk over a message bus, share work through git, and each runs under a dollar cap.

Design docs: [Requirements](docs/requirements.md) and [Design](docs/design.md). The records: [Database design](docs/database.md).

The full department runs on one machine against a NATS server and a Postgres database (milestone 1), and deploys
to Kubernetes with Helm and KEDA (milestone 2). That can be [a small cluster on the same machine](samples/local-cluster/), which
runs the department as a cloud does, or a cloud: [Terraform samples](samples/terraform/) create
the infrastructure on GCP or AWS. People write to it from a terminal or from [Slack](#slack).

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- git 2.38 or newer, and the `gh` CLI, signed in, when your repos are on GitHub
- Claude credentials for the agents: set `ANTHROPIC_API_KEY`

- Postgres, for the records: `vd dev-server` starts the one installed on your machine (macOS:
  `brew install postgresql@18`) or, if there is none, runs it in Docker

The NATS server comes with the dev dependencies (`nats-server-bin`).

## Quick start

```sh
uv sync                                 # install vd and the dev tools
uv run vd init my-dept                  # a department with a manager and a general worker
cd my-dept
# edit project.yaml: name your GitHub organization, or list your repos and the context repo
uv run vd validate                      # check every agent and reference
uv run vd dev-server                    # terminal 1: NATS on localhost:4222, Postgres on 5442, for this machine only
uv run vd run                           # terminal 2: run every agent
uv run vd ask "Add a /health endpoint to the backend"   # terminal 3: send a request and watch it
```

When an agent asks you a question, `vd ask` prints the command to answer it:

```sh
uv run vd reply --to manager-1a2b3c4d5e "Yes, return the build version too"
uv run vd reply "Also add it to the docs"   # go on with your latest request from this folder, also when it is done
uv run vd stop                              # stop that request; what was built so far is kept, and `vd reply` goes on with it
uv run vd backlog add "Add refunds"     # for later: it starts by itself, see Backlog
uv run vd status                        # who is working on what, how it went, and the cost
uv run vd status req-1a2b3c4d5e         # every run of one request
uv run vd watch                         # the same, live, on http://localhost:4280
```

`vd watch` opens on your projects, a box for each with its swarms inside. Repeat `-p` for each department folder you want to see.
Click a box for the swarms of that project: each request has its manager in the middle and its agents around it. Blue is at work, a ring with a
dot is in code review, an empty circle waits, and orange has trouble or needs you: a question to answer or a pull request to merge. A finished request turns gray.
A request with a single agent is a line that says what the agent did.
Click a request to see its agents over time. Click an agent to see its work as it happens (what it says, does and writes), its
messages and its errors, with its team beside it. **Wall** shows everyone at work in the project that way. The page only looks, and only
your own machine can open it. It leaves out commands and what they print, because they can hold a secret.

To open it from your other machines, use a private network such as [Tailscale](https://tailscale.com). Never use a public
link: the page has no sign-in.

```sh
tailscale serve --bg --http=80 localhost:4280
uv run vd watch --name my-machine.my-tailnet.ts.net    # the address that `tailscale serve` prints, without http://
```

An agent sees a new message after its current step, so you, its manager or another agent can also
correct it while it works.

### How many agents at once

`limits.max_agents` in `project.yaml` says how many agents work at the same time, over all requests and machines (default 6). It is the
only number to change on your own machine; on Kubernetes, also raise the role's most copies in `values.yaml`. One place is always left for managers, so at most 5 of the 6 are workers. More work waits its turn.

Raise it when work is often waiting, and one step at a time. The usage limit of your Claude plan is what you reach first: check
`vd status` for a pause. At the limit all agents pause, you get one message with the time it resets, and they go on by themselves with nothing lost.
A limit for only one model also pauses them all.

`vd run --role worker` runs only some roles. `--copies 3` runs three copies of each role in this process, instead of as many as
`max_agents` allows; at most that many of its tasks run at once here. Give a role that must never run twice at once a `vd run` of its own, with `--copies 1`.
Copies of a role split its queue between them. Use `--nats URL` or `VD_NATS` to reach
a NATS server somewhere else, and `--database URL` or `VD_DATABASE` for Postgres.

**Upgrading from a version without Postgres:** let open requests finish first. Their records were in
NATS, and the new version does not read them.

## A department

```
my-dept/
  project.yaml            the team: repos, agents, routes, relationships, limits, channels, backlog
  agents/<name>.md        one agent: a YAML header, then its system prompt
  environments/           the containers agents run in, when they need more than the base image
  skills/<name>/SKILL.md  your own skills, for the agents that list them
  vd.lock                 the exact commit of each linked skill (written by vd, kept in git)
```

The header of an agent's file:

```yaml
---
name: frontend
purpose: Works on the website and checks each change in a real browser.
accepts: A task on the website from a manager, naming the repos and the success criteria.
kind: worker              # or manager
always_on: false          # true: keep a copy running. Default: true for managers, false for workers
model: claude-opus-5-6    # the default
effort: high              # how much it thinks: low, medium, high (the default), xhigh or max
environment: browser      # see Environments; leave it out for the base image
skills: [../skills/deploy]  # folders, or links to folders on GitHub
mcp_servers: {}           # see Skills and MCP servers
repos: []                 # repos it always gets, on top of the ones a task names
web: false                # true: allow the SDK's built-in WebFetch and WebSearch
max_budget_usd: 5         # hard dollar cap per task
timeout_minutes: 30
retries: 3
---
```

Main `project.yaml` keys: `github_org` (see [A GitHub organization](#a-github-organization)) or `repos`, `shared_library` (the repo for code more than one
service uses), `context_repo` (where plans and specs live), `agents`, `routes` (where a
result goes next), `relationships` (who may message whom; leave it out and anyone can
message anyone), `limits` (`max_depth` levels of managers, `max_reports` agents per manager that have not reported back,
`max_agents` at work at once),
`channels` (see [Slack](#slack)), `schedules` (see [Schedules](#schedules)), `events` (see [Events](#events)),
`backlog` (see [Backlog](#backlog)) and `daily_limit` (see [Daily limit](#daily-limit)).

## A GitHub organization

Name an organization, and the department works on all of its repos. You don't list them:

```yaml
github_org: acme
```

1. The agents keep their plans in a **private** repo called `vd-context`. With a GitHub App that may create repos VD makes it, otherwise
   create it yourself; it may be empty. Set `context_repo` for another name.
2. Give the agents access to the whole organization: with a [GitHub App](#secrets) (best, because its token reaches nothing
   else), or with a person's token. `vd run` on your own machine uses your own login, which may reach more.

- **New repos:** VD asks GitHub before each task and each manager's turn, so a repo you create or transfer there can be used
  without an edit or a restart. A GitHub App may see it only with its next token, within half an hour. It needs a first commit, such as a README.
- **Repos that agents make:** a manager creates a repo when the work needs one, without asking: private, with a README. Only a person
  can delete, rename or archive one. With a GitHub App, `vd github-token` creates it, because all agents share one token and only managers may create repos.
- **What is left out:** archived repos, and those the login cannot push to. To keep VD away from more of them, install the App on
  selected repos only. It then sees a new one only after you add it to the installation.
- **Which repo to use:** managers choose by name and by the description on GitHub, so give each repo one.
- **Repos in `repos`:** still possible beside it, for one that needs another `branch` or is not on GitHub. A GitHub repo outside the
  organization is an error.
- **Events:** `main-fails` then looks at every repo that was pushed to in the last 7 days, and needs a `daily_limit`.

## Slack

Send the app a direct message, or mention it in a channel it was added to, and that starts a request. The
agents answer in the message's thread, and what you write in that thread goes to the request's manager,
also after it is done. When another agent asks you something, tap an answer or start yours with its id, as its
message shows.

- **How it is going:** your message gets 👀 when VD has it, and ✅ when the work is done. In between, one message in the thread
  shows the steps and changes by itself.
- **Stop:** tap **Stop** on that message, or write "stop" in the thread. What was built so far is kept. Write in the thread to go on.
- **Questions:** you are tagged only when VD needs you. Tap an answer, or write your own.
- **Agent mode:** Slack labels the app as an agent, shows when it works with a Stop button of its own, and lists its threads as
  sessions. Slack offers some of this only on a paid plan. VD works without it too.
- **Files:** attach screenshots, PDFs or other files of up to 20 MB each. All agents on the request can open them. Agents can send you files
  too, for example a picture of the page they built. For that they need a browser: see [Environments](#environments).
- **Status:** write "status" to see everything that is going on, or in a thread to see only that request. VD answers at once, and no agent
  runs for it.
- **Model:** write "use Sonnet", "use Opus", "use Haiku" or "use Fable" in a thread, or at the start of a request. All agents on that request
  use it from their next step on, until you write "use the default model". Under each answer you see which model wrote it. Code reviews
  keep the model in the agents' files.
- **Follow a pull request:** write "follow" and its link, or "follow PR 12 in shop". It can be anyone's, in any repo of the project. VD
  writes in the thread when its checks finish, when someone reviews or comments, and when it is merged, and tags you when a check fails. No agent runs
  for it. "Unfollow" or "stop" in the thread ends it.
- **Start fresh:** write `!restart` in a thread whose agent is stuck. A new agent rereads the thread and does what is left.
- **Side question:** write `!fork` and your question in a thread. It gets a thread of its own, with what was said so far, and the first one goes
  on. `!fork #sales ...` takes it to another channel, which works only from a public channel.
- **Hello:** add the app to a channel, and it reads the last 50 messages there and suggests two or three tasks.
- **Changes:** when you change or delete a message, the agent that works on it hears of it. Deleting the message that started a request
  stops it.

1. Add the channel to `project.yaml`:
   ```yaml
   channels:
     - adapter: slack
       target: manager            # the manager that gets the requests
       credentials: slack-token   # only for a cluster: the Kubernetes secret with the two tokens
   ```
2. Run `uv run vd slack`. Without tokens it prints a link that creates the Slack app with the right settings
   ([the manifest](src/vdept/channels/slack-manifest.yaml)). Open it, choose your workspace and create the app.
3. On the app's page, get two tokens and keep them like your other [secrets](#secrets), for example in `.env`:
   - **Install App:** install it, and copy the bot token (`xoxb-...`) as `SLACK_BOT_TOKEN`.
   - **Basic Information, App-Level Tokens:** generate one with the scope `connections:write` (`xapp-...`), as
     `SLACK_APP_TOKEN`.
4. Start it next to `vd run`: `uv run --env-file .env vd slack`. It connects out to Slack, so it needs no public
   address.

In a cluster the chart runs it as a pod of its own, which waits until the secret exists:

```sh
kubectl create secret generic slack-token --from-literal=SLACK_BOT_TOKEN=... --from-literal=SLACK_APP_TOKEN=...
```

Everyone in the workspace who can write to the app can start requests, and each one costs money. The app connects one
workspace. It can read every message in the
channels it is added to, because that is how it hears replies in its threads.

A request that starts inside a thread brings the thread's earlier messages along (the first one and the last 49), without those of people from another company.

### Update the Slack app

An app made before Dec 31, 2026 cannot react to messages, open files or show buttons, and is not an agent to Slack. One that you updated on
that day may still lack `files:write`, so agents cannot send you files, or the event `member_joined_channel`, so it does not say hello. The rest works, and `vd slack` says in its log
which permissions are missing. To add it:

1. Open the app on [api.slack.com/apps](https://api.slack.com/apps) and go to **App Manifest**.
2. Replace the YAML there with [the manifest](src/vdept/channels/slack-manifest.yaml) and save.
3. Install the app again: Slack asks for it at the top of the page, and shows the new permissions.
4. Compare the bot token under **Install App** with the one you use. It normally stays the same.
5. Restart `vd slack`.

### Slack for agents

**To let an agent use Slack itself**, such as to read what was discussed in a channel or post in one, give it the
[slack plugin](https://github.com/matiascshaha/agent-commons/tree/main/plugins/slack): its skill and its MCP server. It
also needs `SLACK_BOT_TOKEN` where `vd run` starts, so an agent with a shell can read that token. Its answers to
the person still go through `vd slack`. An app made before this was added needs the scopes in the manifest that it
lacks, and has to be installed again.

## Schedules

A schedule sends a manager the same request every day. The nightly cleanup, which removes unused code with one small
pull request per repo:

```yaml
schedules:
  - name: dead-code
    at: "02:00"                  # with the quotes
    time_zone: America/New_York
    target: manager
    slack_channel: C0123456789   # optional: where it gets a thread. Needs the Slack channel above
    request: Have a worker do the dead-code job of the codebase-maintenance skill on each of our repos. Do not do it yourself.
```

That skill has two more jobs, `duplicates` (merges duplicated code) and `written-rules` (reports where the docs and the
code disagree). Give each its own schedule, an hour apart, because they share one record. A new department's `project.yaml` lists
all three, switched off: take away the `#` in front of `schedules:` and of the jobs you want.

The worker needs the skill the request names, and a new department's worker has this one. Say that a worker does it:
a manager does a small job itself, and it does not have the skill. For the Slack channel, add
the app to it and copy its id from the bottom of the channel's details.

The agents do not watch the clock. `uv run vd start-due` starts what is due and stops, and something has to run it:

- **In a cluster:** nothing to do. The chart has a CronJob for each schedule. It needs Kubernetes 1.27 or later.
- **On a Mac:** save this as `~/Library/LaunchAgents/my-dept.schedule.plist`, with your own folder and times, then run
  `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/my-dept.schedule.plist`. The time is in the Mac's own time zone.
  ```xml
  <?xml version="1.0" encoding="UTF-8"?>
  <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
  <plist version="1.0"><dict>
    <key>Label</key><string>my-dept.schedule</string>
    <key>ProgramArguments</key>
    <array><string>/bin/zsh</string><string>-lc</string><string>cd ~/my-dept &amp;&amp; VD_NATS_WAIT=300 uv run vd start-due</string></array>
    <key>StartCalendarInterval</key>
    <array>  <!-- one <dict> for each schedule's time -->
      <dict><key>Hour</key><integer>2</integer><key>Minute</key><integer>0</integer></dict>
    </array>
    <key>RunAtLoad</key><true/>  <!-- makes up for a time when the Mac was off -->
  </dict></plist>
  ```
- **On another machine:** a line in `crontab -e`, such as `0 2 * * * cd ~/my-dept && uv run vd start-due`.

Running it more often does no harm: a schedule has one request a day, and none before its time. While the last request
is still open, for example because a pull request waits for you, no new one starts: the command looks again the next time it runs. One that
you stopped is over, so the next one starts as usual. Every start
costs money, like any other request. To stop it for good, remove the schedule, and in a cluster deploy again.

## Events

An event starts a request without anyone asking. There is one kind so far: a check that fails on the main branch of one of
your GitHub repos.

```yaml
events:
  - when: main-fails
    target: manager
    slack_channel: C0123456789   # optional: where it gets a thread, as for a schedule
```

`uv run vd start-due` looks at the GitHub Actions runs that pushes to main started, and stops again. When a job failed, a manager gets a request with links
to what failed, and the fix comes as a pull request for you to merge. If main fails already when you turn this on, it
starts right away.

It is the same command that starts the [schedules](#schedules), but now it has to run every 5 minutes:

- **In a cluster:** nothing to do. The chart gets one more CronJob, `<project>-schedule-often`. It reads `GH_TOKEN` from the
  [shared secret](#secrets), not from a manager's own.
- **On a Mac:** use the file from [Schedules](#schedules), but put `<key>StartInterval</key><integer>300</integer>` in place of
  `StartCalendarInterval` and its list. This one job then starts your schedules too, at most 5 minutes late.
- **On another machine:** `*/5 * * * * cd ~/my-dept && uv run vd start-due`, also in place of the line for a schedule.

What it does with a failure:

- **One request for one failure.** What fails while a manager works on that request is looked at when it is done, or after 24 hours.
- **When the fix did not work,** the same manager goes on with its memory.
- **At most 3 times in 24 hours for each repo.** The third time, the manager is told to explain to you what it could not fix.
- **Not seen:** other CI services, runs that a push to main did not start, such as nightly ones, and a job that hangs until its `timeout-minutes`,
  which GitHub reports as cancelled.

Each start costs money, like any other request. Agents read the logs of what failed. On a public repo, others may have
written part of that text, so mind what your agents can reach ([Secrets](#secrets)). To stop it, remove the event, and in
a cluster deploy again.

## Backlog

The backlog is your list of goals. The department starts the next one by itself whenever it has room, also while you are
away. Turn it on in `project.yaml`, then restart `vd run` and `vd slack`. No agent watches the list: `vd start-due`
starts the next goal, so it has to run every 5 minutes, set up as for [events](#events), and a goal can wait that long:

```yaml
daily_limit: {usd: 20, time_zone: America/New_York}   # the backlog needs one, see below
backlog:
  target: manager
  at_once: 1                   # goals the agents work on at the same time
  slack_channel: C0123456789   # optional: where a goal you add in the terminal gets a thread
```

Write to the app in Slack, or put `vd` in front in the terminal:

| Command | What it does |
| --- | --- |
| `backlog` | Shows what is at work, what waits for you, what comes next, and why nothing starts |
| `backlog add Add refunds to the shop` | Adds a goal at the end |
| `backlog move 12 1` | Makes goal 12 the next one |
| `backlog change 12 Add refunds, in euros` | Replaces the text of a goal that has not started |
| `backlog remove 12` | Takes it off the list. If it has started, its work goes on, and it no longer holds up the others |

In Slack, each goal has its thread. What you write there before it starts is added to the goal, and after that it goes to
the manager, like in any request.

- **When a goal waits for you,** for an answer or a merge, the next one starts. Once five wait, nothing starts until you
  take care of one.
- **Put work that builds on other work in one goal.** A goal cannot wait for another one, but a manager does wait for a
  merge between the pieces of its own.
- **You hear about a goal** when it is done, when it fails, or when it needs a decision or a merge from you.
- **When Claude cannot be reached,** the goal at work tries again every 15 minutes for two hours, and no other one starts.

## Daily limit

Once the department has spent `usd` today, work that it started by itself, from the backlog, a schedule or an event, waits
until midnight in `time_zone`. Nothing is lost, and you are told once. What you ask for goes on, and so does a goal or a
scheduled request you write to that day.

- **All work counts,** also what you ask for, except what [the reviewer](#the-reviewer) spends. Nothing limits that for a day, only
  `max_budget_usd` for one review, and `vd status` shows it, as do `backlog` and "status" in Slack. The dollars are Claude Code's own estimates at API prices, so with a Claude
  plan they are not a bill, but still show how much was used.
- **A day can end above it.** What is under way is finished first. A typical worker's task costs under $1, but one where every
  try and review reaches its default cap costs about $19.
- `vd start-due` also sends the work that waited on its way again, up to 5 minutes after midnight. So a daily limit needs it to
  run every 5 minutes too, set up as for [events](#events).
- To change it, edit `project.yaml` and restart `vd run` and `vd slack`.

## Skills and MCP servers

Each agent's file lists its own skills and MCP servers. No other agent gets them (R10):

```yaml
skills:
  - ../skills/deploy                                                # a folder in this department
  - https://github.com/anthropics/skills/tree/main/skills/pdf       # a folder in any GitHub repo
mcp_servers:
  time:                                                             # a program in the agent's container
    command: uvx
    args: [mcp-server-time==2026.11.4]
  tickets:                                                          # a server that already runs somewhere
    url: https://tickets.example.com/mcp
    headers: {Authorization: "Bearer ${TICKETS_TOKEN}"}
```

**Skills.** A skill is a folder with a `SKILL.md`, which needs a `description` in its header. The agent
sees the name and description, and reads the rest when it needs it. Your own skills go in `skills/`.
To link one, open its folder on GitHub and copy the address.

A new department's manager and worker start with the `code-standard` skill: where code goes, what it is called, and
when to add a file or a class (R38). The code review holds each change to it, and to the repo's own `CLAUDE.md` or
`AGENTS.md`, which wins where they differ. The runner also runs the skill's own checks (`checks/check.py`) on each
changed repo. They read only Python, and block only problems the change adds; old ones are listed in the report. They
do not read the repo's `CLAUDE.md`, so a name it allows can still be blocked, and after 3 tries the manager decides.
For another standard, link your own skill named `code-standard`. A department made before this has to add the link
itself, and one that has the link runs `vd upgrade` to get the newest checks:

```yaml
skills:
  - https://github.com/matiascshaha/agent-commons/tree/main/plugins/code-standard/skills/code-standard
```

A new department's manager also starts with three more skills: `requirements-doc`, for the project's `requirements.md` (R60),
`test-plan`, for the cases that must be tested (R59), and `parallelize-agents`, for when to split work between workers and how (R22). An
older department adds these links to its manager's file. For the last one it also copies the part "Aim to finish sooner" from the
[new manager's file](src/vdept/templates/department/agents/manager.md), which says when to open it:

```yaml
  - https://github.com/matiascshaha/agent-commons/tree/main/plugins/requirements-doc/skills/requirements-doc
  - https://github.com/matiascshaha/agent-commons/tree/main/plugins/test-plan/skills/test-plan
  - https://github.com/matiascshaha/agent-commons/tree/main/plugins/parallelize-agents/skills/parallelize-agents
```

A new department's manager and worker also start with Anthropic's
[`frontend-design`](https://github.com/anthropics/skills/tree/main/skills/frontend-design) skill, for pages and screens that do not
look like a template. The manager decides the look once, in its plan, and the workers keep to it. The skill says to confirm the subject
with the client; the agents' files tell them to choose instead, and to say what they chose. An older department adds the link to
both files, and copies "When people will see the result" from the [new manager's file](src/vdept/templates/department/agents/manager.md)
and "Design what people will see" from the [new worker's file](src/vdept/templates/department/agents/worker.md):

```yaml
  - https://github.com/anthropics/skills/tree/main/skills/frontend-design
```

Both also start with Anthropic's [`skill-creator`](https://github.com/anthropics/skills/tree/main/skills/skill-creator) skill, for a
request such as "turn this into a skill". They use it when asked to, not by themselves. The skill interviews a person and waits for
their review; the agents' files tell them to decide instead, and to try the new skill on a few examples, without the
skill's scripts that start `claude` by themselves, because the dollar cap does not count those. The new skill reaches main
through a pull request like any other change, and an agent uses it once its file lists it. An older department adds the link to both files, and copies
"When the request is to make or improve a skill" from the [new manager's file](src/vdept/templates/department/agents/manager.md) and
"Make skills that were tried" from the [new worker's file](src/vdept/templates/department/agents/worker.md):

```yaml
  - https://github.com/anthropics/skills/tree/main/skills/skill-creator
```

The first `vd` command that sees a link records its exact commit in `vd.lock`. Keep that file in git:
everyone gets the same files until you run `vd upgrade`, which moves every link to the newest commit of
its branch or tag. Private repos work with your own git login.

**MCP servers.** Start a package with `uvx` or `npx`, pinned to an exact version. One that is only in a git repo
starts with `uvx --from git+https://...@<full commit>`. Never put a secret
in the file: write `${NAME}`, and set that environment variable where the agent runs (in a cluster,
in the agents' secret). `vd run` stops if one is missing. The base image has `uvx` but not Node. For
a Node server, list its npm package in the agent's [environment](#environments) and use the program it
installs as the `command`.

`vd build` copies an agent's skills into its image and installs its `uvx` servers there, so a
deployed agent downloads neither. An `npx` server is downloaded when it starts.

Web access is separate: the Agent SDK has WebFetch and WebSearch built in. An agent that
needs them opts in with `web: true` in its file; agents without it get no web tools.

## Environments

An environment is the container an agent runs in (R42). An agent that needs more than the base image
(Python, git, `gh` and `uv`) names one in its file, such as `environment: browser`. Several agents can
share it. Each environment is one file, and the file name is its name. Usually it lists packages, as
in `environments/browser.yaml`:

```yaml
packages:
  apt: [chromium]              # system packages
  npm: [prettier@3.4.2]        # also installs Node 24
  pip: [httpie==3.2.4]
```

`npm` and `pip` packages need an exact version, so a later build installs the same one. For `apt` it is
optional, because Debian removes old versions and the build would then fail. `pip` packages share Python
with the library, so the build stops if one needs other versions of the library's dependencies.
For Rust, Go or Ruby, install the toolchain with `apt` or write a Dockerfile.

When packages aren't enough, write a Dockerfile instead, here `environments/infra.Dockerfile`. It must
start from the base image, as in the first two lines, or the build stops:

```dockerfile
ARG BASE
FROM ${BASE}
USER root
COPY --from=hashicorp/terraform:1.14 /bin/terraform /usr/local/bin/terraform
```

The agent still runs as the user `agent`, not as root. Environments apply to images only: `vd run` on
your machine uses the tools you have installed.

To move an older `agents/<name>.Dockerfile`, put it in `environments/` with any files it copies, and add
`environment: <name>` to the agent's header. `vd validate` stops until you do. The Dockerfile now runs
before the department is added, so it cannot use files in `/dept`, and its `CMD` is replaced.

## Images (build and push)

Each agent runs from its own image: its environment, or the library's base image, plus the department,
started as that one role. `vd build` validates first, so any error stops it (R26).

```sh
uv run vd build                               # the base image, environments, then <project>-<agent>:<version> for each agent
uv run vd build --registry ghcr.io/you        # also tag them for your registry
uv run vd push --registry ghcr.io/you         # push with your existing Docker login (or set VD_REGISTRY)
```

The version is the department's git commit (`-dirty` when its folder has uncommitted
changes), then the library version and a hash of the library, for example
`3f9a1c2b7d4e-vd0.1.0-8c1e2f4a`. Upgrading the library gives new tags, and so does
committing upgraded skills, because `vd.lock` is in the department's commit. The cluster then pulls the
new images. Commit before you ship; `--version` replaces the whole version. `--agent worker` builds or
pushes only some agents.

## Deploy to Kubernetes (generate, deploy, ship)

`vd generate` writes one Helm chart for the whole department to `deploy/chart` (R16). It
validates first. Kubernetes is the only target. To run it on your own machine as in the cloud, use the
[local cluster](samples/local-cluster/): one script starts it, and the chart is the same.

```sh
uv run vd generate --registry ghcr.io/you     # Chart.yaml, templates/ and values.yaml
kubectl create secret generic my-dept-secrets \
  --from-literal=ANTHROPIC_API_KEY=... --from-literal=GH_TOKEN=...
helm upgrade --install my-dept deploy/chart --set postgres.enabled=true
```

The chart has:
- a Deployment per agent, running its image as that one role. Each copy is a pod of its own, with its own memory limit, and does
  one task at a time, so a copy that dies takes no other with it
- a KEDA `ScaledObject` for each role whose `maxReplicas` is above `minReplicas`, scaling on
  its NATS queue (install KEDA once per cluster)
- NATS with JetStream in the cluster (or set `nats.enabled: false` and `nats.url` for your own);
  agents wait up to `nats.waitSeconds` (300) for it at startup instead of crashing
- Postgres in the cluster, with `postgres.enabled: true`. It has one copy and nobody backs it up. To use your own instead, leave it
  off, as it is at first, and put the URL in the secret as `VD_DATABASE`
- passwords for both, made up at the first install and kept in the secret `<project>-passwords`. It and the disks stay after
  `helm uninstall`
- a pod named `<project>-desk`, which is where you look and write from (below). No agent runs in it
- a pod that keeps a one-hour token of your [GitHub App](#secrets), with `githubApp.secret`
- a pod for each channel in `project.yaml`, such as [Slack](#slack)
- a CronJob for each [schedule](#schedules) in `project.yaml`, and one that runs every 5 minutes if there are [events](#events),
  a [backlog](#backlog) or a [daily limit](#daily-limit)
- a setup job that creates the tables, streams and role queues (`vd setup`) on every install and upgrade

Write to the department and watch it from your own machine:

```sh
kubectl exec -it deploy/my-dept-desk -- vd ask "Add a /health endpoint"   # also vd status, vd reply, vd backlog
kubectl port-forward deploy/my-dept-desk 4280                             # then open http://localhost:4280, the live page
```

`values.yaml` holds the deployment settings: the registry, the image version and the copies
and resources per role. Edit it freely: running `vd generate` again keeps your values and
refreshes only the agents, their queues and the image version. `vd build` and `vd push` read the registry from
it too.

**One department on several clusters:** put what differs, such as the registry, the memory or the copies, in a small file for each
and give it to `vd deploy` or `vd ship` with `--values` (as often as you like, the last one wins). It is used on top of `values.yaml`
and never written into it. See the one for [your own machine](samples/local-cluster/values.yaml).

**Always on or not** is your choice for each agent, with `always_on` in its file. An always-on agent
starts at `minReplicas: 1`, any other at 0: KEDA starts a copy when a message arrives, which takes
seconds to a minute, and stops it after `cooldownSeconds` without one. Managers are always on by
default and workers are not. Changing `always_on` resets that agent's
`minReplicas` the next time you run `vd generate`, which prints the change. Until then, a `minReplicas`
you set yourself is kept. `maxReplicas` starts at 3 for workers and 1 for the others.

More than one copy of a manager helps only when there are separate requests or scopes, because one copy
at a time is a given manager and handles its messages in order. KEDA counts messages, not managers, so
several messages for one manager can start extra copies that have nothing to do.

**Fewer copies, or an upgrade, does not cut a task short.** A worker that is told to stop takes no new task and finishes the one it
has, within its `terminationGracePeriodSeconds`. If it does not make that, another copy goes on from its saved
conversation and files. A manager stops at once, and its next copy goes on from there. So `helm uninstall` and
`kubectl delete namespace` can take as long as the longest task; `kubectl delete pods --all --force` ends it now.

`vd deploy` and `vd ship` are shortcuts on top of `generate` (R18), using your own kube
context and Helm:

```sh
uv run vd deploy                              # regenerate the chart, check the cluster, helm upgrade --install
uv run vd ship --registry ghcr.io/you         # build, push and deploy, all at the same version
uv run vd deploy -n agents --context kind-dev --wait   # another namespace or cluster; wait until ready
uv run vd ship --context kind-vd --values local.yaml   # with what differs on that cluster
```

Before installing, `vd deploy` stops if a role can scale but KEDA is not in the cluster
(and prints the command to install it), or if `keda.enabled` is false and an agent's `minReplicas` is 0,
because nothing would start it. It warns if the `<project>-secrets` secret is
missing or lacks a key that the agents need. The Helm release is named after the project.

## Secrets

Every agent reads up to three keys from its environment. That is all the library asks for: where you
keep them is up to you.

- `ANTHROPIC_API_KEY`, for Claude. In a cluster, `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` works instead, to use a
  Claude plan.
- `GH_TOKEN`, for GitHub, unless you use a GitHub App (below). The images set git up to use it, through `gh`, so agents clone
  private repos, push branches and open pull requests with it (R23). On your own
  machine, `vd run` uses your normal git login instead.
- `VD_DATABASE`, the Postgres URL, such as `postgresql://user:password@host:5432/vd`. Not needed with `postgres.enabled`.

**What agents can read.** They run shell commands in the same container as VD. VD takes the passwords of Postgres and NATS out of
its environment before it starts an agent (so set them there, not with `--database` or `--nats`), and on Linux no other process of that user can look into VD's (R48). So an agent
cannot change the records or send messages as another one. It can read its Claude key and its GitHub token, because it works
with them. On macOS without containers, an agent can read the passwords too.

**As a GitHub App (R54).** Pushes and pull requests then show up as the App instead of a person, who can review and
approve them, and agents only ever hold a token that ends within an hour.

1. [Create a GitHub App](https://github.com/settings/apps/new) with the webhook off and these repository permissions:
   Contents, Issues and Pull requests read and write; Actions, Checks and Commit statuses read-only. With `github_org`, add
   Repository creation read and write, so that managers can create repos (agents' tokens never have it), and install
   it on that organization, on all repositories; an App that another account owns must allow "Any account" for that. Otherwise
   install it on the department's repos only, which must all belong to one account or organization.
2. Make a private key on the App's page and keep it in a secret store. Whoever has it can act as the App.
3. **In a cluster**, put the key in a secret of its own, and name it and the App's ID in `values.yaml`. The chart then runs one pod that has the key and
   renews the token, which every agent's pod gets as a file. That is all; skip the rest:

   ```sh
   kubectl create secret generic my-dept-github-app --from-file=VD_GITHUB_APP_KEY=app.pem
   # values.yaml:  githubApp: {id: "123456", secret: my-dept-github-app}
   ```

   **Without one**, run this next to the agents, **outside** their containers, with the App's ID in `VD_GITHUB_APP_ID` and the whole
   private key in `VD_GITHUB_APP_KEY`. It keeps a token for the repos in project.yaml, or for `github_org` and nothing else, in a file, and replaces it every
   half hour. With `github_org` it also creates the repos that managers ask for, and needs `--nats` or `VD_NATS` for that, like `vd run`:

   ```sh
   uv run vd github-token --to ~/.vd-github/token
   ```
4. Give each agent's container the file's folder, read-only, and its place inside. Leave out `GH_TOKEN`, and never pass on
   the private key:

   ```sh
   docker run -v ~/.vd-github:/run/github:ro -e VD_GITHUB_TOKEN_FILE=/run/github/token ...
   ```

`gh` in the images reads the file at every call, and git uses `gh`. The token has only the permissions above, even if the
App has more, so agents cannot edit `.github/workflows` with it.

**With a person's token instead.** Create a fine-grained personal access token at
<https://github.com/settings/personal-access-tokens/new>:

- **Repository access:** only the department's repos (project.yaml) and its context repo. With `github_org`, choose the
  organization as resource owner, and all its repositories.
- **Permissions:** Contents, Issues and Pull requests read and write; Commit statuses read-only. Add Workflows read and write
  only if agents should edit `.github/workflows`, and Actions read if you use [events](#events).
- **Expiration:** set one and renew it. A token that expires stops pushes, not the department.

Pushes and pull requests show up as the token's owner; commits keep each agent's name. Any
agent holding the token could merge, though none is asked to. What keeps unverified work out of
`main` is a branch rule on each repo: require a pull request and passing checks on `main`, and
block force pushes.

Add a `.pre-commit-config.yaml` to each repo with your formatters and linters, and workers run
them on the files they change at every commit, whatever model they use. CI still has to run
them too: a commit can skip them.

**On your machine**, set `ANTHROPIC_API_KEY` however you like. Two ways that keep the key out
of your shell history:

```sh
# a .env file with ANTHROPIC_API_KEY=... (`vd init` puts .env in .gitignore)
uv run --env-file .env vd run

# or the macOS Keychain: store it once (it asks for the key), then read it into a run
security add-generic-password -a "$USER" -s anthropic-api-key -w
ANTHROPIC_API_KEY=$(security find-generic-password -s anthropic-api-key -w) uv run vd run
```

**In a cluster**, the agents read the Kubernetes secret `<project>-secrets`. Create it
yourself, or have a secret manager fill it.

To create it yourself without the values reaching your shell history (each `read -s` asks for
a value and does not echo it):

```sh
read -s "CLAUDE?Anthropic API key: "; echo; read -s "GH?GitHub token: "; echo
kubectl -n <namespace> create secret generic <project>-secrets \
  --from-literal=ANTHROPIC_API_KEY="$CLAUDE" --from-literal=GH_TOKEN="$GH"; unset CLAUDE GH
```

To replace it later, `kubectl -n <namespace> delete secret <project>-secrets`, create it
again, then `kubectl -n <namespace> rollout restart deployment` so the agents pick it up.

Or have [External Secrets](https://external-secrets.io) fill it from a secret manager and
keep it in sync. It works with AWS, Google Cloud, Azure, Vault and others. Turn it on in
`deploy/chart/values.yaml`, here with Google Cloud Secret Manager as the example:

```yaml
secrets:
  name: my-dept-secrets
  external:
    provider: {gcpsm: {projectID: my-project}}   # any External Secrets provider
    keys:                                         # variable: its name in the secret manager
      ANTHROPIC_API_KEY: anthropic-api-key
      GH_TOKEN: github-token
    others:                                       # secrets that not every agent may read, by their names in the cluster
      my-dept-github-app: {VD_GITHUB_APP_KEY: github-app-key}
      slack-token: {SLACK_BOT_TOKEN: slack-bot-token, SLACK_APP_TOKEN: slack-app-token}
    refreshInterval: 1h
```

In place of `provider`, `store: {kind: ClusterSecretStore, name: ...}` uses a store that the cluster has already. A
[local cluster](samples/local-cluster/#where-the-secrets-are-kept) does that, to read Bitwarden the same way.

External Secrets must be installed in the cluster, with read access to those secrets; the
[GCP Terraform sample](samples/terraform/gcp/) does both. `vd deploy` stops if `keys` is set
but External Secrets is missing, and warns if `keys` leaves out one that the agents need. A changed key
is copied in within `refreshInterval`, and the agents pick it up when their pods next start.

## How a request flows

1. `vd ask` saves the request and its manager, and puts a message on the manager queue. The copy
   that gets it takes that manager's lock.
2. The manager reads the project's `requirements.md` in the context repo, adds what the request asks for, and asks you when it
   contradicts something you asked for earlier (R60). You can read that file to see everything that was asked for.
   How the software does it goes in `design-decisions.md` next to it: each design choice that matters beyond one piece of work, with
   why, and what else was considered (R66).
   Then it writes its plan to `context/<request>/main/plan.md` in the same repo,
   with the cases that must be tested (R59), and a `## Success criteria` checklist:
   ```
   - [ ] run backend: pytest -q
   - [ ] review: a worker who did not write it approves the API
   ```
3. It assigns tasks to workers (`assign_task`) or hands a sub-scope to another manager
   copy (`delegate_scope`). VD makes each agent's id. A task names the files it changes, and waits while another worker is in them (R64). Workers clone
   the repos fresh, each on a branch of its own from the latest main, do the work and report back. Each agent has its own mailbox.
   Managers and workers follow each repo's own `CLAUDE.md`, or its `AGENTS.md` when it has no `CLAUDE.md`, while they work there (R55).
   A repo's hooks, permissions, MCP servers and skills stay off. If you set `--workdir`, pick a folder with no `CLAUDE.md` in it or
   above it: agents would follow that one too, and miss each repo's `AGENTS.md`.
   When several pieces of work must do something the same way, such as the shape of API errors, the manager decides it first and
   writes it in its plan. One that it adds later is sent to every worker at work. It is then added to the repo's own instructions, so later requests follow it too (R38).
   Before a change is reported done, the runner merges the latest main into it and runs each changed repo's `scripts/check.sh`
   itself, as it is on main (R53), and the code standard's checks (R38).
   A worker is asked to read its own change once before that. Files that tools leave behind, such as `__pycache__`, are never committed.
   Then a fresh Claude, which cannot edit anything, reviews the change against
   the task and the plan (R50). What fails goes back to the same agent to fix; after 3 tries without a pass,
   the manager decides. A change whose review cannot run also goes to the manager, and not to a pull request. A repo without that
   script is reported as not checked, and with [`merged_by: vd`](#let-vd-merge) the change has to add it first.
4. A change that passes gets its own pull request, which the runner opens (R51). **You merge it on GitHub,**
   or VD does if you [turn that on](#let-vd-merge). A [reviewer](#the-reviewer) can check it first. `vd status` lists the pull requests that wait. About once a minute, VD looks at each
   one. The worker that built it is told about failing checks, conflicts with main and comments, and fixes them with its memory,
   also when it had finished. After 3 fixes in a row that did not help, its manager decides.
   For a change that the first manager made itself, you do: it asks you, and makes one more fix after each answer.
   A repo that is not on GitHub has no pull requests: there, the runner merges a change into main as soon as it passes.
5. The manager hears when each piece is merged. When all of them are, `check_criteria` runs on main, and the manager reports done:
   to its parent manager, or to you.

A manager sleeps between messages. When it ends a turn with work left and nothing on its way that would wake it, VD wakes it, up to
three times in a row, and then tells you which success criteria are not met (R65).

### The reviewer

An agent that reviews every pull request, yours too: it comments on what it finds, says how risky the change is, and passes or fails it
with two checks, `vd/review` and `vd/approval` (R40). It never merges or approves. Four Claude sessions look for problems, and three others vote on what they
found. [More about it](docs/reviewer/design.md). It is new: it reviewed three old pull requests as a trial, and has been on
for this repo since Dec 31, 2026. So try it first. This prints a review and posts nothing:

```sh
uv run vd review https://github.com/owner/repo/pull/12   # open or merged; GH_TOKEN for a private repo
uv run vd review ~/code/my-repo --base main              # what is committed there, compared with main
```

To add it to the department:

1. [Create a GitHub App](https://github.com/settings/apps/new) for it, **not the one the other agents work as**, with the webhook off and these repository
   permissions: Checks and Pull requests read and write, Contents read-only. Install it on the repos it should review. Make a private key.
   Only its owner can install a private App. One for more than one account has to be public, and then strangers can install it too: name your
   accounts in step 3, or they spend your Claude plan.
2. Write `agents/reviewer.md` and list `reviewer` under `agents` in project.yaml. What you write below the header is added to its instructions:

   ```markdown
   ---
   name: reviewer
   purpose: Reviews every pull request.
   accepts: Nothing. It finds its work on GitHub.
   kind: reviewer
   max_budget_usd: 15   # the most one review may cost
   ---
   ```
3. Say in `project.yaml` which App it is, where it reviews, and whose changes can pass without a person when their risk is low. An App's name
   ends in `[bot]`. A person on this list also counts as one approval on a pull request that they opened, when only they and Claude wrote
   it. So with `most_people: 1` even a High change of theirs passes `vd/approval` without anyone else approving it:

   ```yaml
   pull_reviews:
     app_id: 123456
     accounts: ["my-github-name", "my-organization"]   # without it, every account that installed the App
     trusted_authors: ["my-department[bot]", "my-github-name"]
     most_people: 1   # a High change needs two approvals, or one for a team of one
   ```
4. Start `vd run` with the whole private key in `VD_REVIEWER_APP_KEY`. In a cluster, put it in the secret `<project>-reviewer-secrets`,
   which only its pod gets. Without a cluster, run it apart from the others,
   with `vd run --role reviewer` in a container or an account of its own: agents have a shell, and whoever has the key can pass any change. Run one copy.

To make its checks count, require both on `main` in the repo's branch rules. In each repo, `.github/RISK.md` can say what is Low, Medium and High and which paths always need a
person, and `REVIEW.md` what not to report.

### Let VD merge

VD can merge its own pull requests, so work goes on while you are away. Add this to `project.yaml` and restart `vd run`:

```yaml
merged_by: vd   # the default is person
```

A pull request is then merged a minute or two after it passed the checks, the code review and its checks on GitHub. With a [reviewer](#the-reviewer) for the
repo's account, VD also waits for its pass, and the workers fix what it finds. Without one, no person sees the change first.
These still wait for you, and the manager tells you: one whose risk needs your approval, one that the reviewer could not finish or has not passed within
two hours (a day while the Claude plan is at its limit), one that a person wrote on, one that a manager let through without a pass, and one that GitHub does not let VD merge, for example because main asks for an approval. To hold one back, write a comment on it.
Every repo needs a `scripts/check.sh` for this, which runs its lint, type checks, tests and build. In a repo without one, the first change adds it.

VD looks at pull requests only while a manager is running, which is always, unless you set `always_on: false`.

If a manager copy dies, its lock runs out and another copy takes over. It picks
up the plan from git and the conversation from the session store. A failed task is
retried with backoff. After the last retry, it goes back to the manager with what was tried.

## Code layout

| Where | What it does |
| --- | --- |
| `cli.py` | The `vd` command |
| `git.py` | Git workspaces: clone, sync and push |
| `github.py` | Pull requests on GitHub, through `gh` |
| `github_app.py` | One-hour tokens from a GitHub App, for `vd github-token` |
| `passwords.py` | Keeping the passwords of Postgres and NATS from the agents' shells |
| `cluster.py` | Writing a Kubernetes secret from inside the cluster |
| `files.py` | Writing a file in one step |
| `department/` | Load and check a department, its environments, routes and relationships, and compile the agent registry |
| `messages/` | The message envelope and subject names |
| `runtime/` | Running the agents: worker and manager runners, their tools and plan files, the checks and the code review, pull requests, and what starts by itself: schedules, the backlog and the daily limit |
| `records/` | Goals, requests, agents, tasks, runs, pull requests, messages, locks and sessions: Postgres, or in memory for tests; the local Postgres |
| `backends/` | The bus: NATS, or in memory for tests |
| `reviewer/` | The agent that reviews pull requests on GitHub, and `vd review` |
| `harness/` | The agent loop: the Claude Agent SDK, or scripted agents for tests |
| `channels/` | The terminal channel, the Slack channel with its checklist, files, status and commands, the backlog's commands, the status view and the live page (`vd watch`) |
| `deploy/` | The base image, one image per environment and one per agent; the Helm chart; deploy and ship |
| `templates/` | The department `vd init` creates, and the chart's fixed templates |

## Tests

```sh
uv run pytest                           # in memory, and on real NATS and Postgres (skipped without Docker or Postgres)
VD_LIVE=1 uv run pytest tests/test_claude_harness.py   # one real Claude task (costs money)
VD_HELM=1 uv run pytest tests/test_chart.py             # the chart, with Helm
VD_CLUSTER=kind-vd uv run pytest tests/cluster -s       # the whole department on a real cluster, 5 minutes, $0
uv run ruff check src tests && uv run ruff format --check src tests
```

The cluster test uses [samples/local-cluster](samples/local-cluster/), with stand-ins for Claude and GitHub only. It ships a department,
kills a worker in the middle of its task, then the database, the bus and every agent at once, and checks that the
request is finished anyway, with no finished step repeated. It runs on GitHub when a pull request changes what a cluster gets.

## Evals

The tests above check the code. The evals check the department's behaviour: given a request,
does the right thing end up merged on main, and how reliably over several trials? Each trial
runs in a fresh Docker sandbox with [Inspect AI](https://inspect.aisi.org.uk/). See [evals/README.md](evals/README.md).

```sh
uv run --group evals inspect eval evals/department.py@check_graders --model mockllm/model   # check the tasks, $0
```
