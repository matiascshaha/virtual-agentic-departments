# The reviewer: Requirements

2026-12-16 · matiascshaha

## 1. Summary

The reviewer is the department's agent that reviews every pull request in the project's GitHub repos,
decides how many people must approve each one, and merges it once it passes. It follows only
Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/)
(October 2026). These requirements detail R40 of the [department's requirements](../requirements.md);
their IDs start with RV so they don't clash with it. How it works is in [design.md](design.md).

Tags: **[placeholder]** = proposed wording to replace; **[restated]** = taken from earlier
decisions, to confirm.

## 2. Motivation and user story

**Motivation.** Agents write code faster than one person can review it. If every change waits on a
person, the department is only as fast as that person; if none does, bugs reach main. The article's
answer: agents review every change and catch the bugs, people approve only where the risk calls for
it, and the rate of incidents shows whether quality holds.

**User story.** A worker finishes a change and opens a pull request. Within a minute the
reviewer posts its findings on the lines they concern and says the change is Low risk. The worker
fixes what was found, the reviewer closes those threads and merges the change, without me. A change
to the CI workflows is High risk, so it waits for my approval on GitHub. When a bug still gets
through, an agent reports it, the department fixes it and closes the gap that let it through, and I
see the incident in the report.

## 3. Goals

| ID | Goal | Requirements under it |
| --- | --- | --- |
| G1 | Every change is reviewed, and findings are real bugs | RV1–RV5 |
| G2 | People are asked only where the risk is | RV6–RV8 |
| G3 | Nothing merges until it passes | RV9–RV12 |
| G4 | The reviewer gets better, and we can tell | RV13–RV18 |
| G5 | Safe and affordable to run | RV19–RV23 |

## 4. Non-goals

- It does not fix code. The author fixes what it finds (RV9).
- It does not comment on style, diagnostics or cleanup; linters and formatters do that (RV2).
- Its eval score does not block anything; it only reports (RV14).
- It does not follow other review designs than the article (RV2).

## 5. Requirements

Open points for each requirement are in section 8. **Status:** Decided = confirmed;
Proposed = acceptance criteria are still an early proposal; Open = direction set,
mechanism not chosen.

### G1 Every change is reviewed, and findings are real bugs

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV1 | Every pull request is reviewed | **[restated]** Every open pull request in the project's repos is reviewed, whoever opened it, within about a minute of each new commit. An agent's pushes are reviewed once it calls `open_pull_request`. On a public repo, a pull request by someone without write access is reviewed only after someone reviews its newest commit on GitHub, or a manager asks. | Decided |
| RV2 | Findings are real bugs, not noise | **[restated]** Agents look at the same time, each with one question: does it solve its problem, fit the system, break something else, open a security hole. Other agents vote on each finding, and it needs most of the votes. Findings only about style, diagnostics or cleanup are dropped, then anything REVIEW.md rules out. The rest are posted on their lines as Important, Nit or Pre-existing. | Decided |
| RV3 | A pull request can't change the rules it is judged by | **[restated]** CLAUDE.md, REVIEW.md and `.github/RISK.md` are read from the base branch. | Decided |
| RV4 | Each repo chooses how hard it looks | **[restated]** `review: quick`, `standard` or `deep` per repo in `project.yaml`; `deep` asks each question twice, with five voters. | Decided |
| RV5 | Long reviews step back | **[restated]** From the third round, if anything is still open, the review asks the author to reconsider the approach, and from then on reviews only what is new. | Decided |

### G2 People are asked only where the risk is

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV6 | The risk decides how many people | A classifier puts each change in a tier from `.github/RISK.md`: Low needs no person, Medium one, High two. A second classifier can still ask for a person on a Low change. With `review.most_people: 1`, High needs one, while the team has one person. | Decided |
| RV7 | Some changes always need a person | **[restated]** Changes to `.github/workflows/` or `.github/actions/`, to the review rules themselves (RISK.md, REVIEW.md, CLAUDE.md), paths RISK.md lists, pull requests by authors not in `review.trusted_authors`, and commits whose email GitHub doesn't link to a trusted author. | Decided |
| RV8 | Only people count as people | **[restated]** A person has write access and is not the department's GitHub identity; an agent's approval never counts. An approval covers one commit, unless a later one has exactly the same content. A trusted author who opened a pull request counts once when every commit is theirs. When the department opened it, the person who asked for the work counts once they approve on GitHub. | Decided |

### G3 Nothing merges until it passes

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV9 | Nothing merges while something blocks | **[restated]** Blocked while a thread is open, a check fails, too few people approved, or a person's request for changes stands. A thread closes when a later commit fixes it, or with a reason. Two commit statuses show it: `vd/review` and `vd/approval`. | Decided |
| RV10 | The reviewer merges | It merges a change once nothing blocks it (RV9): by itself when no person is needed, or after the people it asked for approve. It merges one change at a time, after the repo's checks pass again on the latest main. No agent in the department merges to main (decided Dec 19). | Decided |
| RV11 | People and other tools are held too | Branch protection requires both statuses and CI, branches up to date and conversations resolved. On VD's own repo all of it is on, with admin bypass as the switch: turning bypass off makes it binding for everyone. | Decided |
| RV12 | Changes are checked before review | **[restated]** `open_pull_request` works only once the plan's commands pass, at least one in that repo, and the change has passed the department's own code review, by an agent that did not write it ([R50](../requirements.md)). A repo's pre-commit checks, when it has them, run on every worker commit. | Decided |

### G4 The reviewer gets better, and we can tell

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV13 | We can see what review costs and catches | **[restated]** `vd review-report` shows, for the last merged pull requests: people approving, comments by people, hours waiting on people, rounds, how people answered findings (fixed, wrong, intentional, did not matter), and reverts and incidents as a share of merged pull requests. | Decided |
| RV14 | An eval scores the reviewer | An Inspect task runs the reviewer on past changes that shipped a bug and clean ones, three times each, and reports bugs caught, false alarms, asking too few people, and cost per review, compared with a saved baseline. It runs by hand only (the "Reviewer eval" button or the command line), on the Claude plan token, and only reports. | Decided |
| RV15 | A person confirms each eval case | Each case has `confirmed`. Cases an agent writes start unconfirmed and still run. Cases are confirmed when the person uses the reviewer and checks them. | Decided |
| RV16 | Incidents are recorded | A merged change that broke something is filed as an `incident` issue: what caused it, what fixed it, what broke, and which layer should have caught it. The report counts them, and `vd review-case` turns one into an unconfirmed eval case. | Decided |
| RV17 | Agents report incidents, and the department corrects them | **[placeholder]** An agent that notices something broken on main reports it with the `incident-report` skill, which files the issue and asks the manager to correct it. The manager has a worker diagnose it with `root-cause-analysis`, then fix it and correct the layer that should have caught it, in separate pull requests the reviewer reviews. | Proposed |
| RV18 | Repeated findings become rules | **[placeholder]** Findings that repeat across pull requests are proposed as a lint rule or a REVIEW.md line. | Open |

### G5 Safe and affordable to run

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV19 | The reviewer can only read | **[restated]** Its agents read and search files only: no shell, web or GitHub token. Code, not the model, posts reviews, sets statuses and merges. | Decided |
| RV20 | A review is paid for once | **[restated]** A review is saved before it is posted. A failed one is tried again after 1, 5 and 30 minutes, then the manager is told. | Decided |
| RV21 | The department has its own GitHub identity | A GitHub App, not a person's or a machine account, so its approvals never count as a person's and its tokens are short-lived and per repo. | Decided |
| RV22 | It hears about changes without delay | **[placeholder]** Webhooks from the GitHub App, with a slow check as a fallback for events missed while it was down. Today it checks every minute. | Open |
| RV23 | Existing code is reviewed at night | With `review.nightly: true`, about 20 files a night, and an issue for what it finds. Off for now. | Decided |

## 6. Alternatives considered

| Alternative | Decision | Why |
| --- | --- | --- |
| Extend the existing code-review agent | Rejected | The reviewer is its own core role, built from the article. |
| Name it `pr-reviewer` | Rejected | Kept `reviewer`, to keep it simple. |
| Lint inside Claude-only hooks | Replaced | By each repo's pre-commit checks, which work with any model (RV12). |
| A machine GitHub account | Replaced | By a GitHub App (RV21). |
| Run the eval every day, as in the article | Replaced | By a manual run, for cost (RV14). |
| Detect incidents inside the reviewer | Rejected | Any agent that notices reports it (RV17). |
| A separate "system improvement" skill | Rejected | Finding the layer is part of `incident-report` (RV17). |

## 7. Risks and mitigations

- **An agent could set the two statuses itself.** Agents share one GitHub token today; the reviewer corrects a wrong status within a minute, and the GitHub App removes the shared token (RV21).
- **The reviewer could grade itself.** Eval cases an agent writes stay unconfirmed until a person checks them (RV15).
- **Reviews cost tokens on every commit.** Depth per repo, strangers gated, and each review paid for once (RV4, RV1, RV20).
- **One person approves High changes.** Accepted while the team is one person; set `most_people: 2` when a second can approve (RV6).

## 8. Unresolved questions

### Per requirement

| ID | Open point |
| --- | --- |
| RV17 | Does the correction start by itself when an incident is filed, or wait for a person (for example a label)? Who may file incidents, given evals are Low risk in `.github/RISK.md`? |
| RV18 | How are repeats found across pull requests, and who approves the rule? |
| RV22 | Build webhooks with the GitHub App, or keep checking every minute? |

### Cross-cutting

- Not built yet: managers still merge, through the reviewer (RV10), and only they can open pull requests.
- The department's code review (R50) now checks each change against the plan and for code quality. Should the reviewer still ask whether a change solves its problem and fits the system (RV2), or leave that to R50 so nothing is checked twice?
- No live run on a real pull request yet.

## 9. Future possibilities

- Type checks in each repo's pre-commit checks (RV12).
