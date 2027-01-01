# The reviewer: Requirements

2026-12-31 · matiascshaha

The reviewer is the department's agent that reviews every pull request, says how many people must approve it, and passes or
fails it. These requirements detail R40 of the [department's requirements](../requirements.md). Their IDs start with RV. How it
works is in [design.md](design.md), and why in the [design decisions](../design.md#design-decisions), D82 to D87 and D93.

It follows Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/).
Where the article answers a question, its answer holds (decided Dec 31).

**User story.** A worker finishes a change and opens a pull request. Within a few minutes the reviewer has written what it found next to
the lines, and says that the change is Low risk. The worker fixes it, the reviewer closes those threads, and the change can be merged without
me. A change to the CI workflows waits for my approval on GitHub.

## Requirements

**Status:** Built = in the code and tested, with Claude and GitHub played by the tests; Next = agreed, not built; Open = not agreed yet.

| ID | Requirement | Acceptance criteria | Status |
| --- | --- | --- | --- |
| RV1 | Every pull request is reviewed | Every open pull request that is not a draft is reviewed, whoever opened it, in every repo that the reviewer was given access to. Nobody else can have it review their repos. Each new commit is noticed within about a minute and reviewed. On a public repo, a pull request by someone who cannot write there is reviewed only after someone who can has reviewed that commit. | Built |
| RV2 | Findings are real problems, not noise | It reports a change that does not solve its problem, does not fit the system, breaks something else or opens a security hole. It does not report style, diagnostics, cleanup or what REVIEW.md rules out. Each finding is on its line, as Important, Nit or Pre-existing, with at most three Nits a review. Nothing is posted twice. | Built |
| RV3 | A pull request cannot change the rules it is judged by | CLAUDE.md, REVIEW.md and `.github/RISK.md` are read from the base branch. | Built |
| RV5 | Long reviews step back | From the third round on, if something is still open, the review asks the author to reconsider the approach. After it, only what is new is reviewed, and when the base branch was merged in since, also whether the change undoes something of it. | Built |
| RV6 | The risk decides how many people | Each change is Low, Medium or High, by the rules in the repo's `.github/RISK.md`. Low needs no person, Medium one, High two, or one for a team of one. | Built |
| RV7 | Some changes always need a person | Changes to CI workflows, to the review rules themselves and to paths that RISK.md lists; and pull requests by an author, or with a commit, that the department does not trust. | Built |
| RV8 | Only people count as people | An app's approval never counts. An approval covers one version of the change; a rebase that changes nothing keeps it. A trusted person who opens a pull request counts as one, when only they and Claude wrote it. | Built |
| RV9 | A pull request passes only when nothing blocks it | GitHub shows separately whether the review passed and whether enough people approved. The review does not pass while a comment thread is open. The approval waits for enough people, and fails while someone asks for changes. A thread closes when a later commit fixes it, or when somebody replies with a reason. | Built |
| RV10 | The reviewer does not merge or approve | It only posts what it finds and whether the pull request passes. A person merges, or VD where the department turns that on. This replaces "the reviewer merges" (Dec 19). | Built |
| RV19 | A change cannot misuse its review | Whatever a pull request says, reviewing it runs none of its code, changes nothing in the repo, sends nothing to the web and reads nothing outside the repo. Instructions in it are not followed. | Built |
| RV20 | A review is paid for once | A finished review is not lost or paid for again when the reviewer restarts or GitHub is down. One that fails is tried again up to a limit, and then the pull request says so. At the usage limit of the Claude plan it waits. | Built |
| RV21 | No other agent can speak for it | No other agent can post in its name or pass a pull request, also not its own. | Built |
| RV24 | Its cost is visible | `vd status` shows each review of the last 7 days and its cost, and "status" in Slack what they cost today. Reviews do not count for the daily limit (R62) and do not wait at it. | Built |
| RV25 | It can be tried without posting | A person can get the review of a pull request, open or merged, or of a local branch, with nothing posted. | Built |
| RV11 | VD waits for it | Where VD merges, it merges only what the reviewer passed. Workers fix each finding or reply with a reason, and after three rounds their manager decides. What the reviewer could not finish or has not passed for two hours (a day while the Claude plan is at its limit), and what needs a person's approval, is left to the person. | Built |
| RV14 | Its quality is measured | On past changes with a known bug, and on clean ones: how many bugs it finds, and how many false alarms it raises. Each bug that gets past it is added. | Next |
| RV13 | We can see what it catches | How findings are answered (fixed, or with a reason not to), and how often a person is needed. | Next |
| RV22 | It hears about changes at once | A new commit is noticed within seconds. | Next |
| RV18 | Repeated findings become rules | A problem that keeps coming back is written down as a rule, so that it is caught before the review. | Open |

The numbers that are missing belong to the first reviewer, which was part of VD until Dec 21
([`85d5ce1`](https://github.com/matiascshaha/virtual-agentic-departments/tree/85d5ce1/docs/reviewer)).

## Risks

- **How good it is rests on one trial.** On Dec 31 it reviewed three merged pull requests (6, 18 and 54) without posting. It found two of the three
  bugs we knew of. It missed that the image tag of 6 ignored the library's version. Its 14 findings held up when read against the code. The three
  cost $0.55 to $8.67 at API prices and took up to 3 minutes. Since that day it is on for this repo.
- **Every commit costs a review.** The most that one may cost is `max_budget_usd` in its file.
- **On GitHub's free plan, a private repo cannot require checks.** There its two checks inform, and nothing on GitHub stops a merge.
- **A reply closes a thread, whatever it says.** The reviewer does not judge the reason. The thread stays readable on GitHub, and
  unresolved there until the author resolves it.
