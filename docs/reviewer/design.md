# The reviewer: design (draft)

The reviewer reviews every pull request in the project's GitHub repos, and decides how many people
must approve each one. It meets the requirements in [requirements.md](requirements.md) (RV1–RV23), and follows only
Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/)
(October 2026). How to set it up is in the README, under "Pull request reviews".

Each section says whether it is **built** or **proposed**. Proposed parts are decisions written down
before any code exists, so they can be changed by editing this file.

## Where it sits (built)

- **A core role, like the manager.** Its `soul.md` says `kind: reviewer`. A department has at most one,
  because it covers every repo. It runs as one copy and is always on.
- **It only calls the model when there is something to review.** Everything else is plain code and
  GitHub API calls.
- **It reads, and code writes.** Its questions run with file reading and search only: no shell, web or
  GitHub token. Code, not the model, posts reviews, sets statuses and merges.

## How it gets work (built)

Two ways:

1. **Asked.** A manager's `open_pull_request` tool opens the pull request and sends the reviewer a
   message over NATS. The answer comes back as a message to the manager's job, which waits.
2. **Checking.** Every minute it lists the open pull requests of each repo, whoever opened them, and
   reviews each new commit. This catches pull requests from people and other tools, and new pushes.

A manager's own pushes wait until it calls `open_pull_request`, so half a fix is not reviewed. When
someone else pushes while a manager waits, the manager gets a message.

Why checking and not a webhook: a webhook needs an address GitHub can reach, and checking works the
same on a laptop and in a cluster with nothing exposed. Listing pull requests costs GitHub API calls,
not tokens. **Proposed:** move to webhooks together with the GitHub App (see "Identity"), keeping a
slow check, every 15 minutes and at startup, for events missed while it was down.

## The review (built)

| Step | What happens |
| --- | --- |
| Find | Four agents look at the same time, each with one question: does the change solve its problem, fit the system, break something else, or open a security hole? |
| Vote | Three other agents judge each finding, and it needs most of the votes |
| Filter | Findings only about style, diagnostics or cleanup are dropped, then anything REVIEW.md rules out |
| Risk | A classifier picks the tier from `.github/RISK.md`, and a second one can still ask for a person on a Low change. Path rules are plain code |
| Post | One GitHub review with a comment per finding, marked Important, Nit or Pre-existing, and two statuses on the commit |

**Depth**, set per repo with `review: quick`, `standard` or `deep`:

| Depth | Passes per question | Voters | Effort | Budget |
| --- | --- | --- | --- | --- |
| quick | 1 | 3 | medium | 1x |
| standard | 1 | 3 | high | 1x |
| deep | 2 | 5 | xhigh | 2.5x |

CLAUDE.md, REVIEW.md and RISK.md are read from the base branch, so a pull request cannot change the
rules it is judged by.

**Rounds.** Each new commit is a round. From the third round, if anything is still open, the reviewer
asks the author to step back and reconsider the approach, and from then on reviews only what is new.

## Who must approve (built)

| Tier | People needed |
| --- | --- |
| Low | None |
| Medium | One |
| High | Two, or one with `review.most_people: 1` while the team has only one person |

- **A person** is someone with write access who is not the department's GitHub account. An agent's
  approval never counts as a person's.
- **Trusted authors** (`review.trusted_authors`) get the lighter tiers. Anyone else always needs a
  person, and so does a commit whose email GitHub does not link to a trusted author.
- **A trusted author who opened it** counts as one approval when every commit in it is theirs.
- **Always a person:** changes to CI workflows and actions (`.github/workflows/`, `.github/actions/`),
  and the paths RISK.md lists.
- **An approval covers one commit**, unless a later one has exactly the same content.
- **A request for changes** by a person blocks the merge until they withdraw it.
- **Strangers:** on a public repo, a pull request by someone without write access is reviewed only
  once someone reviews its newest commit on GitHub or a manager asks, so strangers cannot spend your
  money.

## Blocking the merge (built)

Two statuses on each commit:

| Status | Success when | Otherwise |
| --- | --- | --- |
| `vd/review` | Reviewed, and no thread open | Failure: the number of open threads |
| `vd/approval` | Enough people approved | Pending; failure when a person requested changes |

- **A manager merges through the reviewer.** `merge` refuses while anything blocks, then merges one
  change at a time after running the plan's commands again on the latest main, like a merge queue.
- **People and other tools are held by branch protection** on GitHub: required checks (both statuses
  and CI), branches up to date, conversations resolved. On VD's own repo all of that is on, with admin
  bypass on as the switch: turning bypass off makes it binding for everyone.
- **Threads:** nothing merges while one is open. It is fixed (a later commit that fixes it closes it),
  or closed with a reason.

## Reliability (built)

- **A review is paid for once.** It is saved before it is posted, so a crash or a GitHub error in
  between only posts it again.
- **A failed review is retried** after 1, 5 and 30 minutes, then the manager is told.
- **What it remembers** (the round, the last reviewed commit, the tier, who is waiting) is in the blob
  store, not in comments others can edit.
- **A wrong status is corrected** on its next look, within a minute.

## Identity (built, with a planned change)

Today the department uses one GitHub account, whose token is `GH_TOKEN`. Its approvals never count as
a person's. In a cluster, `<project>-reviewer-secrets` can give the reviewer its own token, and the
shared one then needs no access to commit statuses. Both must belong to the same account.

**Open:** an agent that ignores its rules could set the two statuses itself, because agents share one
token; the reviewer corrects it within a minute. On a laptop all agents run as one user, and NATS has
no login, so an agent could still change what the reviewer remembers.

**Proposed:** a GitHub App instead of an account. It acts as `<app>[bot]`, with permissions per repo,
short-lived tokens, and its own webhook. To do before the first live run.

## Nightly review (built, off)

With `review.nightly: true`, it also reviews about 20 files of existing code a night, asking whether
they break in use or open a security hole, and opens an issue for what it finds. Off for now.

## Measuring it (built)

`vd review-report` shows, for the last merged pull requests of each repo:

- **Human time:** people approving per pull request, comments by people, hours waiting on people.
- **Rounds** to pass.
- **How people answered findings:** fixed, wrong, intentional, or did not matter. This is the noise measure.
- **The guardrail:** reverts and incidents, as a share of merged pull requests. If these rise, the
  saved time does not count.

## The eval (built)

[evals/reviewer/](../../evals/reviewer) scores the reviewer on past changes: ones that shipped a bug and
clean ones. It is an Inspect task; each case runs three times.

- **The score:** bugs caught, Important findings per clean change (false alarms), and how often it
  asked too few people. Plus the cost per review.
- **When:** by hand, from the "Reviewer eval" button in GitHub Actions or the command line, after any
  change to the reviewer's prompts, tools or model. Nothing runs it on a schedule, to control cost. It
  runs on the Claude plan token.
- **The baseline:** `evals/reviewer/baseline.json`. The report shows each number as better, same or
  worse than it. When a change is kept, its run becomes the new baseline, in the same pull request.
- **It only reports.** Nothing blocks a merge on the score.
- **Cases are confirmed by a person** (`confirmed: true`). Cases an agent writes stay unconfirmed until
  then, and still run.

## Incidents (partly built, the rest proposed)

An incident is a change that passed every check, merged, and then broke something. Incidents feed
the guardrail number and the eval.

**Built:**

- The Incident issue form (`.github/ISSUE_TEMPLATE/incident.yml`): which pull request caused it, what
  fixed it, what broke, and which layer should have caught it.
- `vd review-report` counts incident issues against the merged pull requests, by layer.
- `vd review-case <issue>` turns an incident issue into an unconfirmed eval case.
- In agent-commons, on a branch not yet merged: the `incident-report` skill (report, diagnose, fix, and
  find the layer that should have caught it) and the `root-cause-analysis` skill.

**Proposed flow:**

1. **Report.** Whichever agent notices something broken on main uses the `incident-report` skill and
   calls a `report_incident` tool. The tool opens the incident issue and sends the manager a request to
   correct it. A person can still use the issue form.
2. **Diagnose.** The manager plans the request. Its first task: a worker runs `root-cause-analysis`,
   finds the mechanism and the commit and pull request that caused it, and posts the diagnosis on the
   issue.
3. **Fix and close the gap.** Two tasks, in parallel once the diagnosis is in, by one worker or two as
   the manager decides:
   - the fix: a revert or a fix-forward, with the failing check as a test;
   - the layer correction: the eval case, test, lint rule or CLAUDE.md line the diagnosis calls for.
4. **Review.** Both pull requests are reviewed by the reviewer and merge by their tier, like any
   change. An eval case written by an agent goes in unconfirmed.

**Where each decision would live:**

| Decision | Where |
| --- | --- |
| How to report, diagnose, fix and find the layer | The `incident-report` and `root-cause-analysis` skills |
| Every agent has those skills | `project.yaml`, the plugins every agent gets |
| "When you notice something broken on main, report it" | The shared instructions every agent gets (`runtime/shared.py`) |
| Filing the issue and triggering the correction | The `report_incident` tool |
| An incident request means diagnose, then fix and layer correction | The manager's instructions (`agents/manager/agents.md`) |
| Pull requests reviewed and merged by tier | Already built (RV9, RV10) |

**To decide:** whether the correction starts by itself when an incident is filed, or waits for a
person (for example, until someone adds a label). Starting by itself spends tokens on every report,
false alarms included.

## Settings

In `project.yaml`:

```yaml
review:
  trusted_authors: []   # GitHub logins whose low-risk changes may merge without a person
  most_people: 1        # High changes need 2 people; 1 while only one person can approve
  nightly: false        # also review some existing code every night
```

Per repo: `review: quick`, `standard` or `deep`. In each repo: `REVIEW.md`, `.github/RISK.md`, a pull
request template, the incident form, and optionally `.pre-commit-config.yaml`.

## Not done yet

- The GitHub App and webhooks (proposed above).
- A first live run on a real pull request.
- The incident flow (proposed above).
- Findings that repeat across pull requests, turned into lint rules or REVIEW.md lines. Today repeats
  are only dropped within one pull request.

## Code

| Where | What |
| --- | --- |
| `src/vdept/runtime/reviewer.py` | The always-on loop: messages, checking pull requests, the nightly pass |
| `src/vdept/runtime/review_requests.py` | Requests from managers, and the answers |
| `src/vdept/runtime/pull_request_tools.py` | The managers' `open_pull_request` and `close_finding` tools |
| `src/vdept/review/change_review/` | Finding, voting, filtering and the risk tier |
| `src/vdept/review/pull_review.py`, `merge_gate.py`, `comments.py` | Rounds, the gate and its statuses, the posted comments |
| `src/vdept/review/prompts/` | The questions each agent is asked |
| `src/vdept/review/pull_request_statistics.py`, `incidents.py` | `vd review-report`, incidents and `vd review-case` |
| `src/vdept/templates/department/agents/reviewer/` | Its `soul.md` and instructions |
| `evals/reviewer/` | The eval, its cases and the baseline |
