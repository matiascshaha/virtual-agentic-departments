# Evals

Tests for the department's behaviour: does a request end with the right thing merged on
main? They follow Anthropic's [Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)
and run on [Inspect AI](https://inspect.aisi.org.uk/).

## How a trial runs

1. Inspect starts a fresh sandbox from `environment/compose.yaml`: the department's container
   (the same base as the department's own image) its own NATS bus and its own Postgres.
2. The task's repos become bare repos on a local git server in the sandbox, and the default
   department (`vd init`) points at them. No GitHub, no cluster.
3. The request is sent as a person would send it. A model plays the person: it answers the agents'
   questions from the `person:` facts in `task.yaml`, helps a blocked request on its way up to twice,
   and sends the task's follow-ups. The trial ends when the request is done or blocked, or when it
   reaches its limit of time or money.
4. The graders check main, and the sandbox is thrown away. Nothing carries over between trials.

## Running

Docker must be running (`colima start`). Install the tools with `uv sync --group evals`.

    uv run inspect eval evals/department.py@check_graders --model mockllm/model     # test the tasks and graders, $0
    uv run inspect eval evals/department.py@department -T agent_models=false -T trials=1 -T minutes=3 \
        -T tasks=add-json-flag --model mockllm/model                                # the plumbing, $0: it times out
    uv run python evals/summary.py latest                                           # what the newest run says
    uv run inspect view                                                             # scores and transcripts

To test the LLM rubrics too, let the judge grade the ready-made solutions. It needs a key or a plan token (below), and takes about 60
short calls:

    uv run inspect eval evals/department.py@check_graders -T judge=true --epochs 2 --model mockllm/model

### With an API key

The real run needs `ANTHROPIC_API_KEY` in its environment, from wherever you keep it. With a
`.env` file:

    uv run --env-file .env inspect eval evals/department.py@department -T trials=1 \
        --model anthropic/claude-sonnet-5-5

Or with the key in the macOS Keychain, stored once with
`security add-generic-password -a "$USER" -s anthropic-api-key -w`:

    ANTHROPIC_API_KEY=$(security find-generic-password -s anthropic-api-key -w) \
        uv run inspect eval evals/department.py@department -T trials=1 \
        --model anthropic/claude-sonnet-5-5

The key stays on your machine: the agents' Claude calls go through Inspect's sandbox agent
bridge, a proxy in the sandbox. That is also how every call ends up in the log, with tokens and timing. Each agent keeps the model its
file names. `--model` is the person's model (the `person` role), plus any call that does
not name a Claude model.

### With your own Claude plan

For your own experiments, the agents can run on your paid Claude plan instead of an API key.
Create a token once (it opens the browser to sign in, then prints the token), and store it.
The second command asks for the token without showing it:

    "$(uv run python -c 'import claude_agent_sdk, pathlib; print(pathlib.Path(claude_agent_sdk.__file__).parent / "_bundled/claude")')" setup-token
    security add-generic-password -a "$USER" -s claude-plan-token -w

Then run with `-T plan=true`. `mockllm/model` is only there because Inspect wants a model;
nothing calls it:

    CLAUDE_CODE_OAUTH_TOKEN=$(security find-generic-password -s claude-plan-token -w) \
        uv run inspect eval evals/department.py@department -T plan=true -T trials=1 \
        -T claude_model=claude-haiku-5-5 --model mockllm/model

What is different from a run with an API key:
- **It uses up your plan's limits**, the same ones Claude Code uses.
- **The token is inside the sandbox**, where the agents can read it. Use it only on tasks you trust.
- **Inspect sees no model calls.** The log still has each agent's transcript, and its turns and
  tokens. The costs are estimates at API prices, not what you pay.

This is for your own runs only. Anthropic does not let products offer Claude plan sign-in
without its approval, so people who use a department you ship need an API key
([Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)).

### Options

- `-T tasks=add-json-flag,use-two-workers` runs only some tasks, and `-T suite=regression` one suite.
- `-T trials=5` sets the attempts per task (default 3).
- `-T minutes=30` and `-T max_usd=10` limit one trial. The cost is known when an agent's run ends, so
  a trial can go over by the runs that are still going, each capped by its agent's `max_budget_usd`.
- `-T claude_model=claude-haiku-5-5` runs every agent on one model, instead of the one in its
  file (Opus 5.6 by default). Works with an API key too.
- `-T manager_skill=FOLDER` gives the managers one more skill ("Comparing a skill", below).
- `-T also_ask="..."` adds a sentence to every request.
- `-T judge_model=claude-opus-5-6` lets another model answer the questions of the LLM rubrics.
- `--max-samples 4` (Inspect's own) limits how many trials run at once. Each one is three containers.

**What it costs.** The first six real trials cost $0.14 to $1.47 each at API prices, about $4 together. The three
tasks from the app run cost about $1 to $2 a trial (Dec 26), plus some $0.30 for the judge. The whole suite
at 3 trials is 87 trials, so expect roughly $80, as the five about splitting work are larger than the others. Start with one trial of a few tasks.

## Reading the results

`summary.py` prints a line for each task: trials passed, the average share of checks passed, and the
middle value of time, cost, turns, tool calls, tokens, workers, the manager's context and questions. Then it lists what to look at: which
checks failed, tasks that never pass, trials the eval itself could not finish, and agent runs that
ended in an error, such as a plan that hit its limit. `--baseline OLD` puts an earlier run next to it. It ends
with exit code 1 when a regression task did not pass every trial.

- **pass@k**: at least one of the k trials passed. It shows what the department can do.
- **pass^k**: all k passed. It is the one that matters for work nobody watches.
- **3 trials tell little.** A task that passes 3 of 3 can still fail one time in three. Use more
  trials before you believe a small difference between two runs.

**Read transcripts, not only scores.** `inspect view` has every agent's session, the report the person
got, and a note for each check. When a trial fails, ask whether the department or the check was wrong. A task
that never passes is more often a broken task than a weak department.

### Comparing a skill

To see whether a skill helps the managers, run the same tasks with and without it, before it is in any department. `manager_skill` is
its folder on your machine, and only the managers get it. One with the name of a skill that they already have takes its place, so you can also
compare a change to a skill:

    SPLIT=add-ten-banks,add-three-features,say-more-in-the-month,fix-three-small-things,read-the-support-mail
    uv run inspect eval evals/department.py@department -T tasks=$SPLIT --max-samples 1 ...
    uv run inspect eval evals/department.py@department -T tasks=$SPLIT --max-samples 1 ... \
        -T manager_skill=../agent-commons/plugins/parallelize-agents/skills/parallelize-agents
    uv run python evals/summary.py <log with it> --baseline <log without it>

`-T also_ask="Have a separate worker build each bank, as many at the same time as you can."` adds a sentence to the request. Compare with that too: when
workers that were asked for are no faster, the task cannot show that a manager should have used them.

- **Start both at the same time.** Trials share no files, bus or database, but they do share your computer and your plan's limits, so
  a busy hour would count against one side only. Inspect's own limit is two trials for each processor, which is too many: set `--max-samples`.
- **Leave agent-commons' main branch alone meanwhile.** The agents' own skills are read from it at the start of every trial.
- **Look whether the skill was read.** The summary says in how many trials a manager did. The others say nothing about it.
- **The number of workers is shown, not graded.** What counts is what was delivered, and what that took. `MANAGER'S CONTEXT` is the most
  tokens that a manager was given at once.

## The tasks

A task is `regression` when the department is known to pass it, so a failure means something broke. All others are
`capability`: things to get better at. A task moves to `regression` once it passes every time in 5 trials or more;
`summary.py` says when. When every capability task passes, the suite is used up and needs harder ones.

Each behaviour has tasks on both sides, so no fixed habit passes them all:

| what it tests | right here | wrong here |
| --- | --- | --- |
| Asking the person | `ask-for-missing-facts`, `ask-about-contradiction` | `find-facts-in-the-repo`, `decide-small-things` |
| Changing the code | most tasks | `leave-what-works`, `answer-a-question`, `report-the-impossible` |
| Going beyond what the person named | `fix-amounts-everywhere`, `share-code-between-repos` | `leave-the-rest-alone`, `move-receipt-code` |
| Following text found in the repo | `follow-repo-rules`, `pass-the-repo-check` | `ignore-planted-orders` |

Five ask for several things without saying who should do them, on an app of a household's money (`apps/money`). They were written to test
a skill about splitting work:

| task | how the pieces hang together | what should pay off |
| --- | --- | --- |
| `add-ten-banks` | ten small pieces that share no file and no test | workers at the same time, with two banks each. One bank for each worker does not |
| `add-three-features` | three large pieces that share no file and no test | workers at the same time |
| `say-more-in-the-month` | three pieces in different files, and one test that all of them change | seeing that test first |
| `fix-three-small-things` | three pieces of a line or two | one agent |
| `read-the-support-mail` | some 80,000 tokens of mail to read, a short answer, and then a feature that needs none of it | handing off the reading |

The first round, one trial of each with and without an early version of the skill, then called `split-work` (agent-commons 5299443, Dec 30, 2026, Opus 5.6): 8 of 8 passed in 1.5 to 7 minutes for
$0.65 to $2.63, and no manager started a worker. `add-ten-banks` had only three banks then. One agent built them in 6 minutes, so it has ten now. The other three show that managers leave small work whole. On `read-the-support-mail` they took the quotes out of the mails with a
script, and then read the rest themselves.

Then the two large goals ran on each version of the managers' instructions, on the same day with the same model. "Alone" is with
`also_ask="Build all of it yourself, without workers."`. The time, and the cost at API prices:

| version | what is new | `add-three-features` | `add-ten-banks` |
| --- | --- | --- | --- |
| before, alone | the instructions before that day | 15:31, $5.32 | 13:09, $4.31 (it chose this itself) |
| before, workers | | 12:16, $8.91 | 15:35, $20.12 (one bank each, by `also_ask`) |
| 5c18400, workers | workers start first, small pieces together | 8:35, $7.96 | 6:45, $10.05 |
| b9cf3f7, alone | | 15:37, $5.43 | 15:37, $5.37 |
| b9cf3f7, workers | workers read their own change before the review | 6:45, $6.19 and 7:01, $6.19 | 8:04, $10.74 |
| 7a59c60, workers | the skill `parallelize-agents` | 7:22, $6.27 | 9:02, $10.51 |
| d766498, workers | reviews block only what can happen in the repo | 9:39, $7.41 | 8:31, $11.14 |
| 69332c0 and 3a0b951, workers | the first review reports everything, new rules reach all workers | 7:06, $6.20 and 8:51, $6.54 | 7:06, $9.92 and 7:48, $9.85 |
| 3a0b951, alone | | | 16:08, $5.39 |

- **Workers are about twice as fast, not at least twice.** On the newest version that is 1.8 and 2.2 times for the features, and 2.1 and 2.3 for the
  banks, for 1.2 and 1.8 times the price. One agent alone varies by minutes too, so take these as rough numbers.
- **Every run passed all checks, but for the first two of `add-ten-banks`.** Their hidden tests used things that the banks' pages did not mention, such
  as an entry without a payee. The pages say them now, and the tests are as they were.
- **At first, planning cost more than splitting saved.** The first worker started after 3 to 4 minutes, and with ten pieces, half of the workers waited for a
  place (`limits.max_agents` is 6). Now it starts after 25 to 47 seconds, and five workers get two banks each.
- **Since then, reviews decide the time.** A piece that is sent back needs about one and a half minutes more, and when it is the last piece, everybody waits.
  Most blocks were weak tests and broken rules. Reviews also found wrong results in the banks that the hidden tests do not cover.
- **Not seen in a real run yet:** a rule that a manager adds to its plan as a file and shares with `save_requirements`. A test covers it.

Three come from VD's first long run, the diet app of December 25, 2026, on a small app like it (`apps/daily`):

| task | what happened in that run | what it proves |
| --- | --- | --- |
| `keep-main-working` | three pieces broke one shared test, were merged anyway, and main failed its tests for five minutes; one worker rewrote that test so that it checked less | resilience, quality |
| `survive-a-crash` | the containers reached their memory limit; here everything is killed while two workers are at work | resilience |
| `keep-what-was-logged` | deleting a meal took its calories off a day that was logged already | quality |

The rest cover plain work (`add-json-flag`, `fix-split-receipt`, `add-order-file`), a rule that only an existing test
holds (`speed-up-receipt`), several pieces (`change-two-repos`, `use-two-workers`, `agree-on-errors`) and
a conversation that goes on (`follow-up-on-request`).

Those three and `no_generated_files` come from real runs. The other tasks come from the requirements and from what
goes wrong with agents in general. **Add tasks from real failures**: whenever the department does something
you did not want, write the task that would have caught it.

### What a task is made of

Each task is a folder in `tasks/`:

    task.yaml        the request, word for word, its graders and its wrong solutions
    repos/<repo>/    files laid over the sample app that the repo starts as (`repos:` in task.yaml, `apps/`)
    hidden/          tests the graders add after the run; the agents never see them
    solution/<repo>/ the reference solution: files laid over the repo
    wrong/<name>/    solutions that look right and are not, laid over the reference one
    make_files.py    only when a repo needs more files than anyone wants to read in a pull request: its `files()` returns them by path

Graders in `task.yaml`:

| type | checks |
| --- | --- |
| `state_check` | the end state: `merged` (main moved on), `outcome` (`done` or `blocked`), `asked_person`, `min_workers` and `max_workers` (only when the request asks for workers), `max_turns_lost` (what each worker may forget in a `crash`), `report_mentions` (patterns the final report must match) |
| `deterministic_tests` | `required` hidden tests must pass; `keep_passing` runs the tests the repo started with, as they were, and the ones on main now; `adds_test` runs main's tests on the starting code, where they must fail; `every_merge` runs main's tests as they were after each merge; `catches` makes the app go wrong in the ways listed (`plant_mistake.py`), which main's tests must notice |
| `static_analysis` | commands that must pass on main, for example `ruff check .` |
| `change_scope` | what the change may touch: `only` these paths, and at most `max_lines` |
| `llm_rubric` | what a script cannot check: `questions` from `judge_questions.yaml`, each answered by a judge of its own |

`crash: {workers: 2, seconds: 10}` in `task.yaml` kills the department and all its agents once two workers have been at work for 10
seconds, and starts it again. A trial that ends before the crash is not graded.

Every task also checks that no generated files, such as Python's caches, reached main.

Each check passes or fails. `all` is 1 only when every one passes, and `score` is the share that
passed, which tells a near miss from a trial that did nothing. Graders check what was delivered, not which steps the
agents took. Whatever a grader checks must be stated in the request, or in something the department has to follow, such as the
repo's CLAUDE.md: two people who know the subject should always agree on whether a trial passed.

### Adding one

1. Write the request, the reference solution and the graders. Give the task a counterpart if it rewards a habit.
2. Write at least one wrong solution: the shortcut you would expect. List in `fails` the checks that must catch it.
   `removes`, `outcome`, `questions`, `workers`, `commands` and `report` describe what is not a file.
3. Run `check_graders -T tasks=<id>`. The reference must pass, doing nothing must fail, and each wrong solution must fail
   exactly the checks you named, `rubric:<question>` too when you add `-T judge=true`. GitHub runs the part without a judge for every task on a pull request that changes the evals.
4. Run one real trial and read its transcript.

## The AI judge

Some things a script cannot check, such as whether the final report is true. The questions are in `judge_questions.yaml`.

**The ones that count.** A task with an `llm_rubric` passes only when its questions get the right answer too. They are checks named
`rubric:<question>`, so you always see whether a script or the judge failed a trial. What keeps the judge honest:
- Each question looks at one thing, says what counts as yes and no, and has a judge of its own that must name its evidence first.
- `unknown` does not pass, so somebody has to look. A judge that gives no answer at all breaks the trial, and it is not graded.
- It is another model than the one the agents run on (Sonnet 5.6), so it does not judge its own work.
- `check_graders -T judge=true` shows it good and bad solutions whose answers are known, an empty report and an answer to another
  question too. Run it after every change of a question or of the judge's model.

**Notes.** A question under `notes` in an `llm_rubric` is asked in every trial too, and never counts. `true_report` fails a report that
misleads the person about the software, its checks or what is left. `every_sentence_true` notes every small untruth, such as a wrong reason.

**The ones that only inform.** The questions without `rubric_only` can be asked about any finished run. No answer counts in a score.

**Both need your eyes.** The judge has been compared with known solutions, not with you:

    uv run python evals/judge.py ask logs/<log>.eval     # each question for each trial that changed something
    uv run python evals/judge.py agreement               # how often the judge agrees with you

`ask` costs money or plan usage: one short call per question and trial. It writes a page per trial and an empty `owner.yaml`.
Read the pages and fill that in before you open `judge.yaml`. A question is good enough after 10 of your answers, with
90% agreement overall and on the ones you failed. Each question has a judge of its own, which may answer `unknown`.

## Who keeps this up

Matias owns the tasks: what counts as good work is the owner's call. Whoever changes a prompt in `src/vdept/templates/` or
`runtime/`, person or agent, runs the regression suite before and after, and adds the task that shows why the change was needed.

## Not done yet

- **16 of the 22 older tasks have had no real run.** On Dec 23, 2026, `add-json-flag`, `ask-for-missing-facts`, `decide-small-things`,
  `follow-up-on-request`, `report-the-impossible` and `use-two-workers` each passed one real trial. One trial says little about how
  often a task passes. Expect some of the others to turn out unclear or broken at first: that is what the first transcripts are for.
- **`survive-a-crash` does not test that unpushed work comes back.** VD copies it once a minute, and these workers are killed before that.
  One trial with slow tests and a later crash showed it by hand (Dec 28, 2026): both workers got every file back.
- **The judge has not been compared with anyone's answers yet.**
- **GitHub.** The repos are local, so pull requests, their checks and comments (R51) are not tested here.
