# Virtual Department

A department of AI agents that plans, builds, reviews and ships software together.
Always-on **managers** own a piece of a request, plan it, split it and see it through.
Short-lived **workers** (system architect, developer, QA, reviewer, or your own roles)
pick up tasks, work on a shared team branch and report back. The agents talk over a
message bus, share work through git, and each runs under a dollar cap.

Design docs: [Requirements](docs/requirements.md), [System design](docs/system-design.md),
[Reviewer requirements and design](docs/reviewer/) and [Architecture diagrams](docs/architecture-diagrams.md).

The full department runs on one machine against a NATS server (milestone 1), and deploys
to Kubernetes with Helm and KEDA (milestone 2). [Terraform samples](samples/terraform/) create
the cloud infrastructure on GCP or AWS. The Slack channel comes next.

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- git (and the `gh` CLI if your repos protect their default branch)
- Claude credentials for the agents: set `ANTHROPIC_API_KEY`

The NATS server comes with the dev dependencies (`nats-server-bin`), so you don't need Docker.

## Quick start

```sh
uv sync                                 # install vd and the dev tools
uv run vd init my-dept                  # a department with a manager and one general worker
cd my-dept
# edit project.yaml: add your repos, the shared library and the context repo
uv run vd validate                      # check every agent and reference
uv run vd dev-server                    # terminal 1: NATS with JetStream on localhost:4222
uv run vd run                           # terminal 2: run every agent
uv run vd ask "Add a /health endpoint to the backend"   # terminal 3: send a request and watch it
```

When an agent asks you a question, `vd ask` prints the command to answer it:

```sh
uv run vd reply req-1a2b3c4d5e/main/manager "Yes, return the build version too"
uv run vd status                        # what started, finished, got blocked or failed, and the cost
```

`vd run --role developer --copies 3` runs only some roles, or several copies of a role.
Copies of a role split its queue between them. Use `--nats URL` or `VD_NATS` to reach
a NATS server somewhere else.

## A department

```
my-dept/
  project.yaml            the team: repos, agents, routes, relationships, limits, channels
  agents/<name>/soul.md   who the agent is (a YAML header, then the persona)
  agents/<name>/agents.md how it works (its workflow)
  skills/<name>/SKILL.md  skills agents can include
```

The header in `soul.md`:

```yaml
---
name: developer
purpose: Implements a well-defined piece of code on the team branch, with tests.
accepts: A coding task from a manager naming the repos and the success criteria.
kind: worker              # or manager, or reviewer
model: claude-opus-5-5
skills: [first-principles]
repos: []                 # repos it always gets, on top of the ones a task names
web: false                # true: allow the SDK's built-in WebFetch and WebSearch
max_budget_usd: 5         # hard dollar cap per task
timeout_minutes: 30
retries: 3
---
```

Main `project.yaml` keys: `repos`, `shared_library` (the repo for code more than one
service uses), `context_repo` (where plans and specs live), `agents`, `routes` (where a
result goes next), `relationships` (who may message whom; leave it out and anyone can
message anyone), `limits` (`max_depth` levels of managers, `max_reports` per manager),
`review` (how pull requests are reviewed, below) and `channels`.

## Shared skills and MCP servers (the commons)

A commons is one repo of skills and MCP servers that every agent and product shares,
whatever AI provider it runs on (R10). It follows the open
[Agent Plugins](https://github.com/agentplugins/agent-plugins-spec) standard, so Codex reads
it as is; `vd commons build` generates the files Claude Code needs.

```sh
uv run vd commons init my-commons --owner me   # a commons with one example plugin
uv run vd commons build -p my-commons          # regenerate the catalog and Claude Code's files
uv run vd commons check -p my-commons          # for CI: the standard, exact pins, no secrets
```

The commons has one small plugin per job (`requirements-doc`, `code-review`, `testing`,
`system-design`, `first-principles`), like Anthropic's official plugin marketplace. A
department lists the ones every agent needs in `project.yaml`, and an agent's `soul.md` adds
its own with `plugins: [first-principles]`:

```yaml
commons:
  url: github.com/you/agent-commons
  ref: stable          # a tag to follow, or an exact commit to pin
  plugins: [requirements-doc, system-design, code-review, testing]   # every agent gets these
```

`vd build` resolves the ref to one commit and bakes the plugins each agent uses into its
image, with the commit as an image label (`vdept.commons.commit`) and their pinned `uvx` MCP
servers pre-installed. Deployed agents never fetch the commons: no GitHub access or token in
the cluster, and every run uses the commit the image was built with. A local `vd run` has no
image, so it resolves the ref at each task start and fetches that commit (cached). Either way
the agent gets the plugins' skills and MCP servers. `vd validate` checks that the commons and
every named plugin exist.

Web access is not a plugin: the Agent SDK has WebFetch and WebSearch built in. An agent that
needs them opts in with `web: true` in its `soul.md`; agents without it get no web tools.

## Pull request reviews (the reviewer)

The `reviewer` agent reviews every pull request in the project's GitHub repos, whoever opened it. It
follows [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/)
(R40): agents look for bugs and security holes at the same time, others vote on each finding, and what
survives is posted on the line as Important, Nit or Pre-existing. Managers can merge only once every thread
is closed, the checks pass and enough people approved:

| Risk | People needed |
| --- | --- |
| Low | None |
| Medium | One |
| High | Two, or one with `review.most_people: 1` |

To set it up:

1. **Give the department its own GitHub account**, with write access to the repos, and use its token as
   `GH_TOKEN`. Approvals by that account never count, so with your own account yours would not count either.
   The token needs to write contents, pull requests, commit statuses and issues, and to read checks.
2. **In `project.yaml`**, list yourself and the department's account under `review.trusted_authors`. Anyone
   else always needs a person, and so does a commit whose email GitHub does not link to a trusted author.
   A new department starts with `most_people: 1`, for a team of one person. Set it to 2 when a second person can approve. Set `review: quick`, `standard` or `deep` on a repo to change how hard it looks.
3. **In each repo**, add a short `REVIEW.md` (what matters in a review), `.github/RISK.md` (what belongs in
   each tier, and the paths that always need people) and a pull request template. This repo's own are examples.
   Add a `.pre-commit-config.yaml` with your formatters and linters, and workers run them on the files they
   change at every commit, whatever model they use. CI still has to run them too: a commit can skip them.
   Copy `.github/ISSUE_TEMPLATE/incident.yml`, and create its label once: `gh label create incident`.
4. **Protect `main`** on GitHub: require a pull request, the statuses `vd/review` and `vd/approval`, your CI
   checks, and all conversations resolved. Without this, the rules hold only for changes merged by a manager.
   Also require branches to be up to date, so that a merge by a person is tested on the latest `main`.
   Leave GitHub's merge queue off: the reviewer does not set its statuses there.

```sh
uv run vd run --role reviewer     # only the reviewer, for pull requests you and your tools open
uv run vd review-report           # human time, reverts, incidents, rounds, and how people answered the findings
uv run vd review-case <issue>     # turn an incident issue into a case for the reviewer's eval
```

**Incidents:** when a bug reaches `main`, or a change is reverted, open an issue with the Incident form:
which pull request caused it, what fixed it, what broke, and which layer should have caught it.
`vd review-report` counts incidents and reverts against the merged pull requests: if they rise, the time
saved does not count. `vd review-case` turns an incident into an unconfirmed case for the reviewer's eval,
in the VD repo's `evals/reviewer/cases/`.

`review.nightly: true` also reviews some existing code every night and opens an issue when it finds bugs. The
`max_budget_usd` in its `soul.md` caps each try at a review (`deep` gets 2.5 times as much), and a failed
review is tried at most `retries` more times. Drafts wait until they are ready. A pull
request by someone without write access is reviewed only once someone with write access approves it or
requests changes, and again only when they do so for a newer commit, so strangers cannot spend your money.
In a private repo everyone who has access counts.

## Images (build and push)

Each agent runs from its own image: the library's base image plus the department, started as
that one role. `vd build` validates first, so any error stops it (R26).

```sh
uv run vd build                               # the base image, then <project>-<agent>:<version> for each agent
uv run vd build --registry ghcr.io/you        # also tag them for your registry
uv run vd push --registry ghcr.io/you         # push with your existing Docker login (or set VD_REGISTRY)
```

The version is the department's git commit (`-dirty` when its folder has uncommitted
changes), then the library version and a hash of the library, then the commons commit
when the department uses a commons, for example `3f9a1c2b7d4e-vd0.1.0-8c1e2f4a-c5d6e7f8a`.
Upgrading the library or moving the commons tag therefore gives new tags, and the cluster
pulls the new code even when the department has not changed. Commit before you ship;
`--version` replaces the whole version. If the department follows a commons tag, `vd ship`
keeps build and deploy at one commons commit; with separate `vd build` and `vd deploy`, a
tag that moves in between names images that were never built, so pass the same `--version`
to both. `--agent worker` builds or
pushes only some agents. An agent that needs extra tools, such as a browser, adds a
`Dockerfile` to its folder, built on top of its image:

```dockerfile
ARG BASE
FROM ${BASE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends chromium
USER agent
```

## Deploy to Kubernetes (generate, deploy, ship)

`vd generate` writes one Helm chart for the whole department to `deploy/chart` (R16). It
validates first. Kubernetes is the only target; for local runs use kind or minikube.

```sh
uv run vd generate --registry ghcr.io/you     # Chart.yaml, templates/ and values.yaml
kubectl create secret generic my-dept-secrets \
  --from-literal=ANTHROPIC_API_KEY=... --from-literal=GH_TOKEN=...
helm upgrade --install my-dept deploy/chart
```

The chart has:
- a Deployment per agent, running its image as that one role
- a KEDA `ScaledObject` for each role whose `maxReplicas` is above `minReplicas`, scaling on
  its NATS queue (install KEDA once per cluster)
- NATS with JetStream in the cluster (or set `nats.enabled: false` and `nats.url` for your own);
  agents wait up to `nats.waitSeconds` (300) for it at startup instead of crashing
- a setup job that creates the streams and role queues (`vd setup`) on every install and upgrade

`values.yaml` holds the deployment settings: the registry, the image version and the copies
and resources per role. Managers default to one always-on copy; other roles to 0 to 3
copies. Edit it freely: running `vd generate` again keeps your values and refreshes only the
agents, their queues and the image version. `vd build` and `vd push` read the registry from
it too. Channel adapters (Slack) are not in the chart yet.

`vd deploy` and `vd ship` are shortcuts on top of `generate` (R18), using your own kube
context and Helm:

```sh
uv run vd deploy                              # regenerate the chart, check the cluster, helm upgrade --install
uv run vd ship --registry ghcr.io/you         # build, push and deploy, all at the same version
uv run vd deploy -n agents --context kind-dev --wait   # another namespace or cluster; wait until ready
```

Before installing, `vd deploy` stops if a role can scale but KEDA is not in the cluster
(and prints the command to install it), and warns if the `<project>-secrets` secret is
missing or lacks one of its two keys. The Helm release is named after the project.

## Secrets

Every agent reads two keys from its environment. That is all the library asks for: where you
keep them is up to you.

- `ANTHROPIC_API_KEY`, for Claude.
- `GH_TOKEN`, for GitHub. The images set git up to use it, through `gh`, so agents clone
  private repos, push branches and open and merge pull requests with it (R23). On your own
  machine, `vd run` uses your normal git login instead.

**The GitHub token.** Create a fine-grained personal access token at
<https://github.com/settings/personal-access-tokens/new>:

- **Repository access:** only the department's repos (project.yaml) and its context repo.
- **Permissions:** Contents and Pull requests read and write. For the reviewer, also Commit statuses and
  Issues read and write, and Checks read. Add Workflows
  read and write only if agents should edit `.github/workflows`.
- **Expiration:** set one and renew it. A token that expires stops pushes, not the department.

Pushes and pull requests show up as the token's owner; commits keep each agent's name. Any
agent holding the token can merge, so what keeps unverified work out of `main` is that the
merge tool merges only once the success criteria pass (R33), plus a branch rule on each repo:
require a pull request and passing checks on `main`, and block force pushes.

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
    refreshInterval: 1h
```

External Secrets must be installed in the cluster, with read access to those secrets; the
[GCP Terraform sample](samples/terraform/gcp/) does both. `vd deploy` stops if `keys` is set
but External Secrets is missing, and warns if `keys` leaves out one of the two. A changed key
is copied in within `refreshInterval`, and the agents pick it up when their pods next start.

## How a request flows

1. `vd ask` puts the request on the entry manager's queue. A manager copy takes it by
   taking a lease on the job `<request>/main/manager`.
2. The manager writes its plan to `context/<request>/main/plan.md` in the context repo,
   with a `## Success criteria` checklist:
   ```
   - [ ] run backend: pytest -q
   - [ ] review: reviewer approves the API
   ```
3. It assigns tasks to workers (`assign_task`) or hands a sub-scope to another manager
   copy (`delegate_scope`). Workers clone the repos fresh onto the team branch
   `<request>/<scope>`, do the work, push and report back. Each job has its own mailbox.
4. When `check_criteria` passes, the manager opens a pull request, answers the reviewer's
   findings, merges and reports done: to its parent manager, or to you. A repo that is not on
   GitHub has no pull request, so there it merges the team branch directly.

If a manager copy dies, its lease expires and another copy takes the job over. It picks
up the plan from git and the conversation from the session store. A failed task is
retried with backoff. After the last retry, it goes back to the manager with what was tried.

## Code layout

| Where | What it does |
| --- | --- |
| `cli.py` | The `vd` command |
| `git.py` | Git workspaces: clone, sync and push |
| `department/` | Load and check a department, its routes and relationships, and compile the agent registry |
| `messages/` | The message envelope and subject names |
| `runtime/` | Running the agents: worker, manager and reviewer runners, their tools and plan files |
| `review/` | Reviewing a pull request: finding, voting, risk, rounds, the merge gate and the statistics |
| `github.py` | Reading and changing pull requests, statuses and issues on GitHub |
| `backends/` | The bus, leases, job registry and session store: NATS, or in memory for tests |
| `harness/` | The agent loop: the Claude Agent SDK, or scripted agents for tests |
| `channels/` | The terminal channel and the status view |
| `deploy/` | The base image and one image per agent; the Helm chart; deploy and ship |
| `commons/` | The commons: authoring (the Agent Plugins format, checks, Claude Code's files) and fetching |
| `templates/` | The department `vd init` creates, and the chart's fixed templates |

## Tests

```sh
uv run pytest                           # in-memory and real-NATS tests, with scripted agents
VD_LIVE=1 uv run pytest tests/test_claude_harness.py   # one real Claude task (costs money)
uv run ruff check src tests && uv run ruff format --check src tests
```

## Evals

The tests above check the code. The evals check the department's behaviour: given a request,
does the right thing end up merged on main, and how reliably over several trials? Each trial
runs in a fresh Docker sandbox with [Inspect AI](https://inspect.aisi.org.uk/). See [evals/README.md](evals/README.md).

```sh
uv run --group evals inspect eval evals/department.py -T agent=oracle --model mockllm/model   # check the tasks, $0
```
