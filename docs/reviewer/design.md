# How the reviewer works

What it must do is in [requirements.md](requirements.md). It follows Anthropic's
[How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/).

## Where it sits

The reviewer is the third kind of agent, next to managers and workers: its file says `kind: reviewer`, and a department has at most one. VD starts
its Claude sessions, keeps what they cost in the records, and runs it in a container of its own. It differs from a worker in three ways:

- **Nobody gives it work.** It looks at GitHub. A manager that handed out reviews would choose how its own team's work is judged, and what people
  open has no manager. So the other agents do not see it, and cannot write to it.
- **It is many short sessions, not one long one.** Code decides which questions are asked and counts the votes.
- **It only reads.** What it posts, and whether the pull request passes, is decided by code from the answers. Words hidden in a change cannot make it
  approve anything.

```mermaid
flowchart LR
    author["A worker, or a person"]
    github[("GitHub")]
    reviewer["Reviewer"]
    sessions["Short Claude sessions<br/>that can only read"]
    person(["A person"])

    author -->|"opens a pull request"| github
    reviewer -->|"looks every minute"| github
    reviewer -->|"one question each"| sessions
    sessions -->|"answers"| reviewer
    reviewer -->|"comments and two checks"| github
    person -->|"approves when the risk asks for it"| github
```

It is not the code review that a change gets before its pull request (R50). That one asks whether the change does what the manager's plan says, and
the author fixes what it finds before anyone sees it. The reviewer asks whether the change is safe to merge.

## One review

```mermaid
flowchart TB
    read["Read the change, and the rules from the base branch"]
    subgraph find["What is wrong"]
        direction TB
        q["4 sessions: solves its problem · fits the system ·<br/>breaks something else · security"]
        repeats["Drop repeats, and what was posted before"]
        vote["3 sessions vote, 2 must agree"]
        rules["Drop what REVIEW.md rules out, and all Nits after the third"]
        q --> repeats --> vote --> rules
    end
    risk["How risky is it"]
    fixed["Which open comments did it fix"]
    post["One review on GitHub, and two checks"]
    read --> find & risk & fixed
    rules & risk & fixed --> post
```

**Reading.** The change is what the branch adds since it left its base. Lock files are left out of it, and shown on their own. A `.gitattributes` in the change
cannot hide code: the diff is taken before the checkout. Text of the pull request goes in tags that it cannot close.

**What each session gets.** A session pays for the diff again with every step it takes, so a long one is most of what a review costs. The four that look for
problems get all of it. The voters get the diff of the files that the findings name, or all of it when a problem shows up in a file that did not change. The one that checks earlier findings gets none. All of them can open any file.

**Budget.** `max_budget_usd` is for one review. Each session gets a share, so one of them cannot use it all up.

**Risk.** One question puts the change in a tier from `.github/RISK.md`. On a Low change a second one can still ask for a person. `trusted_authors` and
`most_people` in project.yaml set whose changes can pass without a person, and the most people that a change needs.
Commits by GitHub's account `claude`, which Claude Code uses, count as those of the person who opened the pull request ([D87](../design.md#d87)).

**The two checks.** `vd/review` says whether the review passed, and `vd/approval` whether enough people approved.

**Open and closed.** One of the reviewer's threads is closed for `vd/review` once it has a second comment: "Fixed in" by the reviewer, or anybody's reason.
VD's other agents take "Fixed in" as closed too, so it wakes no worker and holds no merge of VD's.
GitHub still shows it as unresolved, because it lets only an App that can change code [resolve a thread](https://github.com/orgs/community/discussions/44650).
Where the repo's branch rules ask for resolved conversations, the author resolves it.

**Rounds.** Each new commit is a round. After the third, the four sessions get only what is new since the last one, and look only at that. When main was merged in
since then, they get the whole diff too, to see whether the change undoes something of main's. The question
about the risk always gets the whole diff.

## What it remembers

There is no table for it. What the reviewer knows about a commit, such as the round, the risk and a review that is not posted yet, is hidden in its own
check on that commit. GitHub lets only the App that made a check change it, and the reviewer reads only its own. So it can restart, or move to another
machine, at any time. The records only get one row in `runs` for each review, with its cost.

## Asking GitHub every minute

It asks for the App's installations, their repos and the open pull requests. GitHub does not count an answer that has not changed. A new commit stops the review of
the one before. At most three reviews run at once. When there is a web server, a webhook can start the same look.

The other agents reach GitHub through `gh` (`github.py`). The reviewer does not, because it has a token for each account that installed its App.

## Where it lives

| Where, in `src/vdept/reviewer/` | What |
| --- | --- |
| `runner.py` | The agent: looks every minute, starts and stops reviews, tries again |
| `reviewing.py` | One round on one pull request: check out, review, post |
| `gate.py`, `comments.py`, `memory.py` | Whether it passes, what it writes, what it remembers |
| `client.py`, `pulls.py`, `checks.py` | GitHub |
| `review/` | The review itself. It knows nothing about GitHub |
| `review/prompts/` | What each session is asked |
| `trial.py` | `vd review` |
