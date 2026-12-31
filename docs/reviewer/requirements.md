# The reviewer: Requirements

2026-12-31 · matiascshaha

The reviewer is the department's agent that reviews every pull request, says how many people must approve it, and passes or
fails it. These requirements detail R40 of the [department's requirements](../requirements.md). Their IDs start with RV. How it
works is in [design.md](design.md).

It follows Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/).
Where the article answers a question, its answer holds (decided Dec 31).

**User story.** A worker finishes a change and opens a pull request. Within a few minutes the reviewer has written what it found next to
the lines, and says that the change is Low risk. The worker fixes it, the reviewer closes those threads, and the change can be merged without
me. A change to the CI workflows waits for my approval on GitHub.

## Requirements

**Status:** Built = in the code and tested, with Claude and GitHub played by the tests; Next = agreed, not built; Open = not agreed yet.

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV1 | Every pull request is reviewed | Every open pull request that is not a draft is reviewed, whoever opened it, in every repo where the reviewer's GitHub App is installed. It looks once a minute, and reviews each new commit. On a public repo, a pull request by someone who cannot write there is reviewed only after someone who can has reviewed that commit. | Built |
| RV2 | Findings are real problems, not noise | Four Claude sessions look at the same time, each with one question: does the change solve its problem, fit the system, break something else, open a security hole. Three others vote on each finding, and two must agree. Style, diagnostics and cleanup are dropped, then what REVIEW.md rules out. The rest is posted on its line as Important, Nit or Pre-existing, with at most three Nits a review. Nothing is posted twice. | Built |
| RV3 | A pull request cannot change the rules it is judged by | CLAUDE.md, REVIEW.md and `.github/RISK.md` are read from the base branch. | Built |
| RV5 | Long reviews step back | From the third round on, if something is still open, the review asks the author to reconsider the approach. After it, only what is new is reviewed. | Built |
| RV6 | The risk decides how many people | One question puts the change in a tier from `.github/RISK.md`: Low needs no person, Medium one, High two. A second one can still ask for a person on a Low change. With `most_people: 1`, High needs one, for a team of one. | Built |
| RV7 | Some changes always need a person | Changes to CI workflows, to the review rules themselves and to paths that RISK.md lists; and pull requests by an author, or with a commit, that is not in `trusted_authors`. | Built |
| RV8 | Only people count as people | An app's approval never counts. An approval covers one version of the change; a rebase that changes nothing keeps it. A trusted person who wrote the whole change counts as one. | Built |
| RV9 | A pull request passes only when nothing blocks it | Two checks on GitHub say so: `vd/review` fails while a comment thread is open, and `vd/approval` waits until enough people approved and fails while someone asks for changes. A thread closes when a later commit fixes it, or when somebody replies with a reason. | Built |
| RV10 | The reviewer does not merge or approve | It only posts findings and the two checks. A person merges, or VD with `merged_by: vd`. This replaces "the reviewer merges" (Dec 19). | Built |
| RV19 | Its sessions can only read | They read and search the files of the pull request's repo: no shell, no web, no GitHub token, no other file. Code, not the model, writes on GitHub. | Built |
| RV20 | A review is paid for once | A finished review is kept until it is posted, also over a restart. One that fails is tried again after 1, 5 and 30 minutes. Then the check fails and says so. At the usage limit of the Claude plan it waits. | Built |
| RV21 | It has its own GitHub identity | A GitHub App that no other agent can use, so an agent cannot pass its own work. | Built |
| RV24 | What it costs is in the records | `vd status` shows each review of the last 7 days and its cost. Reviews count for the daily limit (R62), but do not wait at it. | Built |
| RV25 | It can be tried without posting | `vd review` prints the review of a pull request, open or merged, or of a local branch. | Built |
| RV11 | VD waits for it | With `merged_by: vd`, VD merges only what the reviewer passed. Workers fix each finding or reply with a reason, and after three rounds their manager decides. | Next |
| RV14 | An eval scores it | Past changes with a known bug, and clean ones: how many bugs it finds, and how many false alarms it raises. Each bug that gets past it becomes a case. | Next |
| RV13 | We can see what it catches | How findings are answered (fixed, or with a reason not to), and how often a person is needed. | Next |
| RV22 | It hears about changes at once | Webhooks from GitHub, once there is a web server. Until then it looks every minute. | Next |
| RV18 | Repeated findings become rules | As a lint rule or a line in REVIEW.md. | Open |

The numbers that are missing belong to the first reviewer, which was part of VD until Dec 21
([`85d5ce1`](https://github.com/matiascshaha/virtual-agentic-departments/tree/85d5ce1/docs/reviewer)).

## Risks

- **It has never reviewed a real pull request.** Until it has, nobody knows how many bugs it finds or how many false alarms it raises.
- **Every commit costs a review.** The most that one may cost is `max_budget_usd` in its file.
- **On GitHub's free plan, a private repo cannot require checks.** There its two checks inform, and nothing on GitHub stops a merge.
- **A reply closes a thread, whatever it says.** The reviewer does not judge the reason. The thread stays readable on GitHub.
