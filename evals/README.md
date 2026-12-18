# Evals

Tests for the department's behaviour: does a request end with the right thing merged on
main? They follow Anthropic's [Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)
and run on [Inspect AI](https://inspect.aisi.org.uk/).

## How a trial runs

1. Inspect starts a fresh sandbox from `environment/compose.yaml`: the department's container
   (the same base as the department's own image) its own NATS bus and its own Postgres.
2. The task's repo becomes a bare repo on a local git server in the sandbox, and the default
   department (`vd init`) points at it. No GitHub, no cluster.
3. A solver works the task:
   - `department`: the agents on the bus, with the request sent as a person would. A model plays
     the person and answers the agents' questions from the `person:` facts in `task.yaml`.
   - `oracle`: the task's reference solution.
   - `noop`: does nothing.
4. The graders check main, and the sandbox is thrown away. Nothing carries over between trials.

## Running

Docker must be running (`colima start`). Install the tools with `uv sync --group evals`.

    uv run inspect eval evals/department.py -T agent=oracle --model mockllm/model   # every task must pass, $0
    uv run inspect eval evals/department.py -T agent=noop --model mockllm/model     # every task must fail, $0
    uv run inspect eval evals/department.py -T agent=department -T agent_models=false -T trials=1 -T minutes=3 \
        --model mockllm/model                                                       # the plumbing, $0
    uv run inspect view                                                             # scores and transcripts

### With an API key

The real run needs `ANTHROPIC_API_KEY` in its environment, from wherever you keep it. With a
`.env` file:

    uv run --env-file .env inspect eval evals/department.py -T agent=department -T trials=1 \
        --model anthropic/claude-sonnet-5-5

Or with the key in the macOS Keychain, stored once with
`security add-generic-password -a "$USER" -s anthropic-api-key -w`:

    ANTHROPIC_API_KEY=$(security find-generic-password -s anthropic-api-key -w) \
        uv run inspect eval evals/department.py -T agent=department -T trials=1 \
        --model anthropic/claude-sonnet-5-5

The key stays on your machine: the agents' Claude calls go through Inspect's sandbox agent
bridge, a proxy in the sandbox. That is also how every call ends up in the log, with tokens and timing. Each agent keeps the model its
file names. `--model` is the person's model (the `person` role), plus any call that does
not name a Claude model. Each agent's `max_budget_usd` still caps what one task can spend.

### With your own Claude plan

For your own experiments, the agents can run on your paid Claude plan instead of an API key.
Create a token once (it opens the browser to sign in, then prints the token), and store it.
The second command asks for the token without showing it:

    "$(uv run python -c 'import claude_agent_sdk, pathlib; print(pathlib.Path(claude_agent_sdk.__file__).parent / "_bundled/claude")')" setup-token
    security add-generic-password -a "$USER" -s claude-plan-token -w

Then run with `-T plan=true`. `mockllm/model` is only there because Inspect wants a model;
nothing calls it:

    CLAUDE_CODE_OAUTH_TOKEN=$(security find-generic-password -s claude-plan-token -w) \
        uv run inspect eval evals/department.py -T agent=department -T plan=true -T trials=1 \
        -T claude_model=claude-haiku-5-5 --model mockllm/model

What is different from a run with an API key:
- **It uses up your plan's limits**, the same ones Claude Code uses.
- **The token is inside the sandbox**, where the agents can read it. Use it only on tasks you trust.
- **Inspect sees no model calls.** The log has each agent's transcript instead, without token
  counts. The costs `vd status` shows are estimates at API prices, not what you pay.

This is for your own runs only. Anthropic does not let products offer Claude plan sign-in
without its approval, so people who use a department you ship need an API key
([Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)).

### Options

- `-T claude_model=claude-haiku-5-5` runs every agent on one model, instead of the one in its
  file (Opus 5.5 by default). Works with an API key too.
- `-T trials=5` sets the attempts per task (default 3).
- `-T tasks=add-json-flag` runs only some tasks.

The results show each grader's mean, pass@k (at least one of the k trials passed) and pass^k
(all k passed). pass^k is the one that matters for a department that merges on its own.

Run `oracle` and `noop` after adding or changing a task. If the reference solution fails, the
task or a grader is broken. If doing nothing passes, a grader can be passed without doing the work.

## A task

Each task is a folder in `tasks/`:

    task.yaml        the request, word for word, and its graders
    repo/            what the department starts from
    hidden/          tests the graders add after the run; the agents never see them
    solution/        the reference solution: files laid over the repo

Graders in `task.yaml`:

| type | checks |
| --- | --- |
| `state_check` | the end state: `merged` (main moved on), `outcome` (`done`, `blocked` or `timeout`), `asked_person` (whether the department asked the person anything) |
| `static_analysis` | commands that must pass on main, for example `ruff check .` |
| `deterministic_tests` | `required` hidden tests must pass (fail-to-pass); `keep_passing` runs the repo's own tests (pass-to-pass) |

Each grader scores 1 or 0, and `all` is 1 only when every grader passes. Graders check what
ended up on main, not which steps the agents took. Write the request so that everything a
grader checks is stated in it.

## Not done yet

- **No real run yet.** The department has run against a mock model, which checks the plumbing:
  the agents' calls reach Inspect, and the run times out as it should.
- **Each model call in the log does not say which agent made it.** Its system prompt shows that.
- **A request that ends `blocked` ends the trial.** The person does not answer a blocked report yet.
- **LLM-rubric graders**, for example code quality. These need checking against human grades first.
- **More tasks**, in balanced pairs (should / should not). For example: a vague request should
  get a question, and an impossible one should end blocked with nothing merged.

## The reviewer

`reviewer/task.py` scores the pull request reviewer (R40) on its own, on Inspect like the
department's evals. `reviewer/cases/` holds past changes from this repo: ones that shipped a bug,
with the bug described, and clean ones. Run it after any change to the reviewer's prompts, tools
or model, and keep the change only if the score does not get worse.

    uv run --group evals inspect eval evals/reviewer/task.py --model mockllm/model                    # every case
    uv run --group evals inspect eval evals/reviewer/task.py --model mockllm/model --sample-id gitignore-comment
    uv run --group evals inspect view                                                                    # compare runs

Each case runs three times (`-T trials=3`), because one answer can be luck. The score has three
numbers: `bugs_caught`, the share of known bugs the reviewer found; `false_alarms`, Important
findings per clean change; and `asked_too_few`, how often it asked fewer people than the case says
it should. `usd_per_review` is what one review cost. Each sample's explanation says caught, MISSED
or clean.

The reviewer runs on this machine, with no sandbox and no Docker, on the model its file names.
It uses `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` from the environment (see above).
`mockllm/model` is only there because Inspect wants a model; nothing calls it. `-T depth=deep` and
`-T max_usd=5` change how hard it looks and its limit per review.

**From GitHub:** the "Reviewer eval" workflow runs it on your Claude plan when you start it from
the Actions tab, and nothing starts it on its own. It puts the score on the run's summary page and
keeps Inspect's logs as an artifact. It only reports: no check fails because the score went down.
Store the plan token as a secret once (see "With your own Claude plan" above to create it):

    security find-generic-password -s claude-plan-token -w | gh secret set CLAUDE_CODE_OAUTH_TOKEN

Each run uses up your plan's limits, like Claude Code does, and the dollars it shows are estimates
at API prices.

**The baseline:** `reviewer/baseline.json` holds the numbers to beat. The report shows each number
next to the baseline's, as better, same or worse, when the run had the same cases. When a change
to the reviewer is kept, its run becomes the new baseline, committed in the same pull request: take
`baseline.json` from the run's logs on GitHub, or save it from a run on your machine:

    uv run --group evals python evals/reviewer/report.py logs --save

A case from before this repo had CLAUDE.md and RISK.md uses today's. It does not get today's
REVIEW.md, because some of its checks were written after these bugs.

Every bug that gets past the reviewer becomes a case: file it as an incident issue, then
`uv run vd review-case <issue URL>` writes the case here. `confirmed: false` means nobody who knows
the code has checked yet that the case is right.
