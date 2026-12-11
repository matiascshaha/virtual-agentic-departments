# Evals

Tests for the department's behaviour: does a request end with the right thing merged on
main? They follow Anthropic's [Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)
and run on [Inspect AI](https://inspect.aisi.org.uk/).

## How a trial runs

1. Inspect starts a fresh sandbox from `environment/compose.yaml`: the department's container
   (the same base as the department's own image) and its own NATS bus.
2. The task's repo becomes a bare repo on a local git server in the sandbox, and the default
   department (`vd init`) points at it. No GitHub, no cluster.
3. A solver works the task:
   - `department`: the agents on the bus, with the request sent as a person would. This needs your `ANTHROPIC_API_KEY`.
   - `oracle`: the task's reference solution.
   - `noop`: does nothing.
4. The graders check main, and the sandbox is thrown away. Nothing carries over between trials.

## Running

Docker must be running (`colima start`). Install the tools with `uv sync --group evals`.

    uv run inspect eval evals/department.py -T agent=oracle --model mockllm/model   # every task must pass, $0
    uv run inspect eval evals/department.py -T agent=noop --model mockllm/model     # every task must fail, $0
    uv run inspect view                                                             # scores and transcripts

Options:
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
| `state_check` | the end state, for example `expect: {merged: true}` (main moved on) |
| `static_analysis` | commands that must pass on main, for example `ruff check .` |
| `deterministic_tests` | `required` hidden tests must pass (fail-to-pass); `keep_passing` runs the repo's own tests (pass-to-pass) |

Each grader scores 1 or 0, and `all` is 1 only when every grader passes. Graders check what
ended up on main, not which steps the agents took. Write the request so that everything a
grader checks is stated in it.

## Not done yet

- **The `department` solver has not been run yet.** It still needs:
  - a simulated person who answers the agents' questions;
  - the agents' transcripts and costs in the Inspect log.
- **LLM-rubric graders**, for example code quality. These need checking against human grades first.
- **More tasks**, in balanced pairs (should / should not). For example: a vague request should
  get a question, and an impossible one should end blocked with nothing merged.
