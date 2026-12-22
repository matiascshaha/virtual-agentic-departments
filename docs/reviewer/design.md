# How the reviewer works

> This describes the first reviewer, which was part of VD and was removed on Dec 21. The PR bot (R40), a separate
> project, replaces it and can reuse its code: the last version that has it is
> [`85d5ce1`](https://github.com/matiascshaha/virtual-agentic-departments/tree/85d5ce1).

A department writes code faster than one person can read it. If every change waits for that person,
the department is only as fast as they are. If no change waits, bugs reach main. The reviewer sits
between the two: AI reviews every pull request, and a person is asked only when the change is
risky enough to need one.

It follows Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/)
(October 2026), and nothing else. What it must do is in [requirements.md](requirements.md). This
document explains how it does it.

## Where it sits

The reviewer is a core role, like the manager: its file says `kind: reviewer`, and a department
has one. It covers every GitHub repo in the project, runs as a single copy, and is always on. It only
calls the model when there is something to review, so an idle reviewer costs nothing.

To review a change, the reviewer spawns **subagents**: short Claude sessions inside its own
process, each given one job, such as finding one kind of bug or voting on a finding. A subagent
lives only until it answers, usually a minute or two, and returns its answer to the reviewer. It
is not a department agent: it has no folder, no pod and no mailbox. A review spawns about nine.

```mermaid
flowchart LR
    workers["Workers<br/>write the change"]
    manager["Manager<br/>opens and merges"]
    reviewer["Reviewer"]
    github[("GitHub<br/>pull requests, reviews,<br/>statuses")]
    person(["A person<br/>approves when asked"])

    workers -->|"push a branch"| github
    manager -->|"open_pull_request"| reviewer
    reviewer -->|"posts findings and statuses"| github
    reviewer -->|"result"| manager
    person -->|"approves on GitHub"| github
    github -->|"what changed, who approved"| reviewer
    manager -->|"merge, through the reviewer"| github
```

Two rules shape everything else:

- **The model only reads.** The subagents that review a change can read and search the repo, and
  nothing more: no shell, no web, no GitHub token. Plain code posts the review, sets the statuses and
  merges. A prompt hidden in a diff can't make the reviewer approve itself.
- **A pull request can't change the rules it's judged by.** CLAUDE.md, REVIEW.md and
  `.github/RISK.md` are read from the base branch, not from the change.

## How work reaches it

Pull requests arrive two ways.

When a manager is done, it calls `open_pull_request`. That opens the pull request, sends the
reviewer a message over NATS, and the manager's job waits for the answer. A manager's earlier pushes
aren't reviewed, so half a fix never is.

Everything else is found by looking. Every minute the reviewer lists the open pull requests in each
repo, whoever opened them, and reviews any commit it hasn't seen. That catches pull requests from
people and other tools, and new pushes to old ones. Looking instead of waiting for a webhook means
nothing has to be reachable from the internet, so it works the same on a laptop and in a cluster.
Listing pull requests costs API calls, not tokens.

```mermaid
sequenceDiagram
    participant M as Manager
    participant R as Reviewer
    participant G as GitHub

    M->>G: open the pull request
    M->>R: please review (NATS)
    R->>G: set vd/review to pending
    R->>R: review the change
    R->>G: post the review and statuses
    R-->>M: findings, tier, what still blocks
    loop every minute
        R->>G: list open pull requests
        R->>R: review commits it hasn't seen
    end
```

On a public repo, strangers could otherwise spend your money by opening pull requests. So a pull
request from someone without write access waits until someone reviews its newest commit on GitHub, or
a manager asks.

## What one review does

A review answers three questions at the same time: what is wrong with this change, how risky is
it, and which earlier findings did it fix.

```mermaid
flowchart TB
    read["Read the change<br/>diff, title, description,<br/>CLAUDE.md and REVIEW.md from the base"]
    subgraph find["Find what's wrong"]
        direction TB
        q1["Does it solve its problem?"]
        q2["Does it fit the system?"]
        q3["Does it break something else?"]
        q4["Does it open a security hole?"]
        repeats["Drop repeats of earlier findings"]
        vote["Voters judge each finding"]
        rules["Drop what REVIEW.md rules out"]
        q1 & q2 & q3 & q4 --> repeats --> vote --> rules
    end
    risk["Pick the risk tier"]
    fixed["Check which open findings are fixed"]
    post["Post one GitHub review<br/>and two statuses"]

    read --> find & risk & fixed
    rules & risk & fixed --> post
```

**Reading the change.** The reviewer checks out the repo and takes the diff from where the branch
left main. Each subagent gets the diff, the pull request's title and description, and the project's
rules: every CLAUDE.md and REVIEW.md on the base branch, from the repo's root down to each folder the
change touches. Lock files are cut short, since they are long and rarely where the bug is. On a later
round, the subagents also see what is new since the last review.

**Finding.** Four subagents look at once, each with a single question. One question per subagent keeps
each one focused, and running them side by side keeps a review to minutes. A `deep` repo asks each
question twice.

**Voting.** Finders over-report, and a review full of false alarms teaches people to ignore it. So
every finding goes to three other subagents (five on `deep`), who see the same change and judge whether
it is real and how much it matters. A finding needs most of the votes to survive. It is also dropped
when most of the voters who think it's real say it's only about style, diagnostics or cleanup:
linters and formatters handle that, and the reviewer looks for bugs. Then anything the repo's
REVIEW.md says not to flag is dropped.

**Posting.** What survives is posted as one GitHub review, with a comment on the line each finding is
about:

| Mark | Means |
| --- | --- |
| 🔴 Important | A bug that should be fixed before merging |
| 🟡 Nit | Worth fixing, but not blocking on its own |
| 🟣 Pre-existing | A real problem the change didn't cause |

Each review has a budget. Most of it goes to finding and voting, and a little each to the risk tier
and to checking fixes. A repo can set `review: quick`, `standard` or `deep` to trade cost for care:

| Depth | Passes per question | Voters | Effort | Budget |
| --- | --- | --- | --- | --- |
| quick | 1 | 3 | medium | 1x |
| standard | 1 | 3 | high | 1x |
| deep | 2 | 5 | xhigh | 2.5x |

## Deciding who must approve

Most changes are safe to merge once the review is clean. Some need a person, and a few need two.
The reviewer sorts each change into a tier, and the tier sets how many people must approve.

```mermaid
flowchart TB
    tier["A classifier picks a tier<br/>from .github/RISK.md"]
    paths{"Does it touch a path<br/>that always needs people?"}
    low{"Is it Low?"}
    second{"A second classifier:<br/>does it need a person anyway?"}
    done["People needed:<br/>Low 0 · Medium 1 · High 2"]

    tier --> paths
    paths -->|"yes: raise to that number"| done
    paths -->|"no"| low
    low -->|"no"| done
    low -->|"yes"| second
    second -->|"yes: one person"| done
    second -->|"no: no person"| done
```

**The tiers** come from the repo's `.github/RISK.md`, written by its owners. Without one, Low is docs
and internal features, Medium is ordinary product changes, and High is billing, sign-in, permissions,
releases and data migrations. The second classifier is there because one look at risk can be wrong
in the cheap direction, and that is the expensive mistake.

**Some paths always need a person**, decided by plain code, not the model: CI workflows and actions,
the review rules themselves (RISK.md, REVIEW.md, CLAUDE.md), and whatever RISK.md lists under
"Always needs a person" or "Always needs two people".

**Only people count.** A person has write access and is not the department's own GitHub identity, so
an agent's approval never counts. An approval covers one commit; pushing again needs a new one,
unless the new commit has exactly the same content. Authors not in `review.trusted_authors` always
need a person, and so does a commit GitHub can't link to a trusted author. A trusted author who
opened the pull request counts as one approval when every commit is theirs. With
`review.most_people: 1`, High needs one person, for a team of one.

## Holding the merge

The reviewer shows its verdict as two statuses on the newest commit:

| Status | Passes when | Otherwise |
| --- | --- | --- |
| `vd/review` | Reviewed, and no thread is open | Fails, with the number of open threads |
| `vd/approval` | Enough people approved | Pending; fails when a person requested changes |

Managers merge through the reviewer. `merge` refuses while anything blocks: an open thread, a failing
check, too few approvals, or a person's request for changes. Then it merges one pull request at a
time, after running the plan's commands again on the latest main, like a merge queue. People and
other tools are held by branch protection on GitHub, which requires the two statuses and CI.

```mermaid
stateDiagram-v2
    [*] --> Reviewing: new commit
    Reviewing --> Blocked: open threads, failing checks,<br/>or too few people
    Reviewing --> Ready: clean, checks pass,<br/>enough people
    Blocked --> Reviewing: author pushes a fix
    Blocked --> Ready: threads closed with a reason,<br/>a person approves
    Ready --> Merged: merge, after the checks<br/>pass again on main
    Merged --> [*]
```

## Rounds

Each new commit is a round. The reviewer checks which open findings the commit fixed and closes
their threads, says what is still open, and reviews the change again. A thread can also be closed
with a reason, when the author disagrees.

When a change keeps coming back, more patches rarely help. From the third round, if anything is
still open, the review asks the author to step back and reconsider the approach, and from then on it
reviews only what is new.

## Keeping it reliable

- **A review is paid for once.** It's saved before it's posted, so a crash or a GitHub error in
  between only posts it again.
- **Failures are retried** after 1, 5 and 30 minutes, then the manager is told.
- **What it remembers** (the round, the last commit reviewed, the tier, who is waiting) lives in the
  blob store, not in comments anyone can edit.
- **Statuses are corrected.** If a status doesn't match what the reviewer decided, it is set back on
  the next look, within a minute. Agents share one GitHub token today, so an agent could set one;
  the GitHub App in the requirements (RV21) removes that.

## Knowing whether it works

A reviewer that approves everything looks fast. The article measures three things instead: how much
human time reviews take, whether the findings are worth reading, and whether bugs still get through.

**The report.** `vd review-report` looks at the last merged pull requests: how many people approved
each, how long they waited on people, how many rounds it took, how people answered findings (fixed,
wrong, intentional, didn't matter), and reverts and incidents as a share of merges. If incidents rise,
the time saved doesn't count.

**The eval.** [evals/reviewer/](https://github.com/matiascshaha/virtual-agentic-departments/tree/85d5ce1/evals/reviewer) is an Inspect task that runs the reviewer on
past changes: some that shipped a bug, and some clean. Each runs three times, because one run of a
model is noisy. It reports bugs caught, false alarms on clean changes, how often it asked too few
people, and the cost per review, each against a saved baseline. Run it by hand, from the "Reviewer
eval" button in GitHub Actions or the command line, after changing the reviewer's prompts, tools or
model.

**Incidents** close the loop. An incident is a change that passed review, merged, and broke
something. It's filed as an issue with the Incident form, which records what caused it and which
layer should have caught it. The report counts them, and `vd review-case` turns one into an eval
case, so the next version of the reviewer is scored on the bug the last one missed. A person
confirms each case before it counts as settled.

```mermaid
flowchart LR
    merged["A change merges"]
    broke["Something breaks"]
    issue["Incident issue<br/>cause, fix, layer"]
    report["review-report<br/>counts it"]
    case["vd review-case<br/>new eval case"]
    eval["Reviewer eval<br/>scores the next version"]
    better["A better reviewer"]

    merged --> broke --> issue
    issue --> report
    issue --> case --> eval --> better --> merged
```

**At night**, with `review.nightly: true`, the reviewer also reads about 20 files of existing code,
asking whether they break in use or open a security hole, and opens an issue for what it finds. It
is off for now.

What comes next, such as agents reporting incidents themselves, webhooks, and turning repeated
findings into rules, is in [requirements.md](requirements.md).

## Where it lives

| Where | What |
| --- | --- |
| `src/vdept/runtime/reviewer.py` | The always-on loop: messages, looking at pull requests, the nightly pass |
| `src/vdept/runtime/review_requests.py` | Requests from managers, and the answers |
| `src/vdept/runtime/pull_request_tools.py` | The managers' `open_pull_request` and `close_finding` |
| `src/vdept/review/change_review/` | Reading the change, finding, voting, the risk tier |
| `src/vdept/review/pull_review.py`, `merge_gate.py`, `comments.py` | Rounds, the gate and its statuses, the posted comments |
| `src/vdept/review/prompts/` | What each subagent is asked |
| `src/vdept/review/pull_request_statistics.py`, `incidents.py` | `vd review-report`, incidents, `vd review-case` |
| `evals/reviewer/` | The eval and its cases |
