"""Evals for the department, run with Inspect AI (evals/README.md).

Each task folder in evals/tasks/ holds a task.yaml (the request and its graders), the repo
the department starts from, the hidden tests, and a reference solution. One trial:

1. Inspect starts a fresh sandbox (environment/compose.yaml): the department's container, its own NATS and Postgres.
2. setup: the task's repo becomes a bare repo on a local git server, and the department points at it.
3. A solver works the task: the department itself, the reference solution (`oracle`), or nothing (`noop`).
4. The graders check the outcome on main, and Inspect throws the sandbox away.

    inspect eval evals/department.py -T agent=oracle --model mockllm/model   # check the tasks and graders, $0
    inspect eval evals/department.py -T agent=noop --model mockllm/model     # every task must fail
    inspect eval evals/department.py -T agent=department -T agent_models=false --model mockllm/model  # plumbing, $0
    inspect eval evals/department.py -T agent=department --model anthropic/claude-sonnet-5-5         # the real thing
    inspect eval evals/department.py -T agent=department -T plan=true --model mockllm/model          # on your Claude plan
"""

from __future__ import annotations

import json
import os
import shlex
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import yaml
from inspect_ai import Epochs, Task, task
from inspect_ai.agent import sandbox_agent_bridge
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.log import transcript
from inspect_ai.model import ChatMessageSystem, ChatMessageUser, get_model
from inspect_ai.scorer import Score, Target, mean, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import sandbox

Person = Callable[[str, str], Awaitable[str]]  # (system prompt, question) -> answer

HERE = Path(__file__).parent
TASKS = HERE / "tasks"
GIT = "/srv/git"
DEPT = "/srv/dept"
NATS = "nats://nats:4222"
CHECKOUT = "/tmp/grade"  # where the graders clone main
OUTBOX = "/tmp/outbox.jsonl"  # what the department sent the person
RUN_LOG = "/tmp/vd-run.log"
PLAN_PERSON = "claude-sonnet-5-5"  # plays the person on a plan run, unless claude_model is set


@task
def department(
    agent: str = "department",
    trials: int = 3,
    tasks: str | None = None,
    minutes: int = 30,
    agent_models: bool = True,
    claude_model: str | None = None,
    plan: bool = False,
) -> Task:
    """agent: department, oracle or noop. trials: attempts per task. tasks: comma-separated task ids.
    minutes: how long the department gets per trial. claude_model: the model every agent uses,
    instead of the one in its file. agent_models, plan: see run_department."""
    if plan and not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        raise ValueError("plan=true needs CLAUDE_CODE_OAUTH_TOKEN; `claude setup-token` creates one (evals/README.md)")
    run = run_on_plan(minutes, claude_model or PLAN_PERSON) if plan else run_department(minutes, agent_models)
    solvers = {"department": lambda: run, "oracle": oracle, "noop": noop}
    if agent not in solvers:
        raise ValueError(f"agent must be one of {', '.join(solvers)}")
    return Task(
        dataset=MemoryDataset(load_tasks(tasks.split(",") if tasks else None)),
        solver=[setup(claude_model), solvers[agent]()],
        scorer=graders(),
        sandbox=("docker", str(HERE / "environment" / ("compose.plan.yaml" if plan else "compose.yaml"))),
        epochs=Epochs(trials, ["mean", f"pass_at_{trials}", f"pass_k_{trials}"]),
    )


def load_tasks(only: list[str] | None = None) -> list[Sample]:
    samples = []
    for spec_file in sorted(TASKS.glob("*/task.yaml")):
        folder = spec_file.parent
        spec = yaml.safe_load(spec_file.read_text())
        if only and spec["id"] not in only:
            continue
        repo = folder / "repo"
        files = {f"/task/repo/{p.relative_to(repo)}": str(p) for p in repo.rglob("*") if p.is_file()}
        samples.append(Sample(id=spec["id"], input=spec["request"], files=files, metadata={"spec": spec, "folder": str(folder)}))
    if only and len(samples) != len(only):
        raise ValueError(f"unknown task ids in {only}")
    return samples


async def sh(command: str, timeout: int = 300) -> tuple[bool, str]:
    result = await sandbox().exec(["bash", "-lc", command], timeout=timeout)
    return result.success, (result.stdout + result.stderr).strip()


async def must(command: str, timeout: int = 300) -> str:
    ok, output = await sh(command, timeout)
    if not ok:
        raise RuntimeError(f"`{command}` failed:\n{output}")
    return output


# --- solvers -----------------------------------------------------------------------------


@solver
def setup(claude_model: str | None = None) -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        model = shlex.quote(claude_model) if claude_model else ""
        state.metadata["start"] = (await must(f"python /opt/evals/setup_trial.py /task/repo {model}")).splitlines()[-1]
        await must(f"vd validate --path {DEPT}")
        return state

    return solve


@solver
def oracle() -> Solver:
    """The reference solution: proves the task can be passed and the graders are set up right."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        solution = Path(state.metadata["folder"]) / "solution"
        await must(f"git clone -q {GIT}/app.git /tmp/oracle")
        for path in solution.rglob("*"):
            if path.is_file():
                await sandbox().write_file(f"/tmp/oracle/{path.relative_to(solution)}", path.read_text())
        await must(
            "cd /tmp/oracle && git add -A && git -c user.name=oracle -c user.email=oracle@evals commit -q -m 'Reference solution' "
            "&& git push -q origin main"
        )
        state.metadata.update(outcome="done", questions=[])
        return state

    return solve


@solver
def noop() -> Solver:
    """Does nothing: every grader that expects work must fail, or it can be passed without solving the task."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        return state

    return solve


@solver
def run_department(minutes: int = 30, agent_models: bool = True) -> Solver:
    """The department as `vd run` runs it, with the request sent and questions answered as a person would.

    Every Claude call the agents make goes through Inspect's sandbox agent bridge, so the log
    holds them all, with tokens and timing. The API key stays on your machine. Each agent keeps
    the model its file names; with agent_models=False every call goes to the eval's --model
    instead (mockllm/model for a $0 check of the plumbing). The person is the `person` model
    role, by default the eval's --model.
    """

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        async with sandbox_agent_bridge(model_resolver=_agent_model if agent_models else None) as bridge:
            claude = f"ANTHROPIC_BASE_URL=http://localhost:{bridge.port} ANTHROPIC_API_KEY=via-inspect-bridge"
            await work(state, minutes, inspect_person, claude)
        await record(state)
        return state

    return solve


@solver
def run_on_plan(minutes: int, person_model: str) -> Solver:
    """The same as run_department, but the agents and the person run on your own Claude plan.

    Claude Code in the sandbox signs in with CLAUDE_CODE_OAUTH_TOKEN (compose.plan.yaml) and
    calls Anthropic directly, so Inspect sees no model calls. The agents' transcripts are added
    to the log after the run. The agents can read the token: use this only on tasks you trust.
    """

    async def person(system_prompt: str, question: str) -> str:
        args = " ".join(shlex.quote(a) for a in (person_model, system_prompt, question))
        return await must(f"python /opt/evals/person.py {args}")

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        await work(state, minutes, person)
        await record(state, sessions=True)
        return state

    return solve


async def work(state: TaskState, minutes: int, person: Person, env: str = "") -> None:
    """Start the department, send it the request, and talk to it until it ends."""
    await must(f"vd setup --path {DEPT} --nats {NATS}")
    await must(f"{env} nohup vd run --path {DEPT} --nats {NATS} --workdir /tmp/work > {RUN_LOG} 2>&1 &")
    request_id = await must(f"python /opt/evals/channel.py send {shlex.quote(state.input_text)}")
    await must(f"nohup python /opt/evals/channel.py watch {request_id} > {OUTBOX} 2> /tmp/watch.log &")
    outcome, questions = await converse(state, minutes, person)
    state.metadata.update(outcome=outcome, questions=questions)


async def record(state: TaskState, sessions: bool = False) -> None:
    """Add what the department did to the eval log."""
    _, status = await sh(f"vd status --path {DEPT} --nats {NATS}")
    report = json.loads(await must(f"python /opt/evals/report.py {RUN_LOG}"))
    transcript().info(f"Outcome: {state.metadata['outcome']}\n\n{status}", source="department")
    transcript().info(report["run_log"], source="vd run log (last 20 kB)")
    if sessions:
        for name, text in report["sessions"].items():
            transcript().info(text, source=f"session {name}")


def _agent_model(name: str) -> str | None:
    """Send each agent's Claude calls to the model it asked for, not the eval's --model."""
    name = name.removeprefix("anthropic/")
    return f"anthropic/{name}" if name.startswith("claude") else None


PERSON = """You asked a software department for this:

{request}
{facts}
The department sent you the message below. Reply as that person, in one to three sentences.
Answer only from what you know above; if it does not cover the question, say they can decide.
Do not write code or do the work for them."""


async def inspect_person(system_prompt: str, question: str) -> str:
    reply = await get_model(role="person").generate([ChatMessageSystem(content=system_prompt), ChatMessageUser(content=question)])
    return reply.completion


async def converse(state: TaskState, minutes: int, person: Person) -> tuple[str, list[dict]]:
    """Read what the department sends the person, answer its questions, and stop when the request
    is done or blocked (or the time is up). Returns the outcome and the questions with their answers."""
    spec = state.metadata["spec"]
    facts = f"\nWhat you know:\n{spec['person']}\n" if spec.get("person") else ""
    system_prompt = PERSON.format(request=state.input_text, facts=facts)
    questions: list[dict] = []
    seen = 0
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        await anyio.sleep(5)
        _, text = await sh(f"cat {OUTBOX} 2>/dev/null")
        lines = text.splitlines()
        for line in lines[seen:]:
            env = json.loads(line)
            to_person = env["to"] == "human" and (env.get("scope") or "main") == "main"
            if env["type"] == "human.question" and env["payload"].get("expects_reply"):
                question = env["payload"]["text"]
                answer = await person(system_prompt, question)
                questions.append({"from": env["from"], "question": question, "answer": answer})
                await must(f"python /opt/evals/channel.py reply {shlex.quote(env['reply_to'])} {shlex.quote(answer)}")
            elif env["type"] in ("task.done", "task.blocked") and to_person:
                return env["type"].removeprefix("task."), questions
        seen = len(lines)
    return "timeout", questions


# --- graders -----------------------------------------------------------------------------


@scorer(metrics={"*": [mean()]})
def graders():
    """Runs the graders in task.yaml against main. Each gives 1 or 0; `all` is 1 only when every one passes."""

    async def score(state: TaskState, target: Target) -> Score:
        spec, folder = state.metadata["spec"], Path(state.metadata["folder"])
        await must(f"rm -rf {CHECKOUT} && git clone -q {GIT}/app.git {CHECKOUT}")
        results: dict[str, float] = {}
        notes: list[str] = []
        for grader in spec["graders"]:
            async for name, ok, note in GRADERS[grader["type"]](grader, state, folder):
                results[name] = 1.0 if ok else 0.0
                notes.append(f"{'PASS' if ok else 'FAIL'} {name}: {note}")
        results["all"] = 1.0 if all(results.values()) else 0.0
        return Score(value=results, explanation="\n".join(notes))

    return score


async def state_check(grader: dict, state: TaskState, folder: Path):
    expect = grader["expect"]
    if "merged" in expect:
        head = await must(f"git -C {GIT}/app.git rev-parse main")
        merged = head != state.metadata["start"]
        yield "merged", merged == expect["merged"], f"main {'moved to ' + head[:8] if merged else 'is unchanged'}"
    if "outcome" in expect:
        outcome = state.metadata.get("outcome")
        yield "outcome", outcome == expect["outcome"], f"the request ended {outcome}"
    if "asked_person" in expect:
        asked = len(state.metadata.get("questions", []))
        yield "asked_person", (asked > 0) == expect["asked_person"], f"{asked} question(s) to the person"


async def static_analysis(grader: dict, state: TaskState, folder: Path):
    failed = []
    for command in grader["commands"]:
        ok, output = await sh(f"cd {CHECKOUT} && {command}")
        if not ok:
            failed.append(f"`{command}`:\n{output[-1500:]}")
    yield "static", not failed, "\n".join(failed) or ", ".join(grader["commands"]) + ": clean"


async def deterministic_tests(grader: dict, state: TaskState, folder: Path):
    if grader.get("keep_passing"):
        ok, output = await sh(f"cd {CHECKOUT} && python -m pytest -q -p no:cacheprovider")
        yield "tests_existing", ok, output[-1500:]
    hidden = []
    for rel in grader.get("required", []):
        dest = f"{CHECKOUT}/.hidden/{Path(rel).name}"
        await sandbox().write_file(dest, (folder / rel).read_text())
        hidden.append(dest)
    if hidden:
        ok, output = await sh(f"cd {CHECKOUT} && python -m pytest -q -p no:cacheprovider {' '.join(hidden)}")
        yield "tests_required", ok, output[-1500:]


GRADERS = {"state_check": state_check, "static_analysis": static_analysis, "deterministic_tests": deterministic_tests}
