"""Evals for the department, run with Inspect AI (evals/README.md).

Each task folder in evals/tasks/ holds a task.yaml (the request and its graders), what differs from
the sample app the department starts from, the hidden tests, a reference solution and wrong ones. One trial:

1. Inspect starts a fresh sandbox (environment/compose.yaml): the department's container, its own NATS and Postgres.
2. setup: the task's repos become bare repos on a local git server, and the department points at them.
3. The department works on the request. A model plays the person who asked.
4. The graders check the outcome on main (graders.py), and Inspect throws the sandbox away.

    inspect eval evals/department.py@check_graders --model mockllm/model              # check the tasks and graders, $0
    inspect eval evals/department.py@department -T agent_models=false --model mockllm/model   # plumbing, $0
    inspect eval evals/department.py@department --model anthropic/claude-sonnet-5-5           # the real thing
    inspect eval evals/department.py@department -T plan=true --model mockllm/model            # on your Claude plan
"""

from __future__ import annotations

import json
import os
import runpy
import shlex
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import NamedTuple

import anyio
import yaml
from graders import GIT, as_expected, graders, must, sh
from inspect_ai import Epochs, Task, task
from inspect_ai.agent import sandbox_agent_bridge
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.log import transcript
from inspect_ai.model import ChatMessageSystem, ChatMessageUser, get_model
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import sandbox
from judge import JUDGE, rubric

Person = Callable[[str, str], Awaitable[str]]  # (system prompt, question) -> answer

HERE = Path(__file__).parent
TASKS = HERE / "tasks"
APPS = HERE / "apps"
DEPT = "/srv/dept"
SKILLS = "/task/skills"
NATS = "nats://nats:4222"
OUTBOX = "/tmp/outbox.jsonl"  # what the department sent the person
RUN_LOG = "/tmp/vd-run.log"
RUN_PID = "/tmp/vd-run.pid"
PLAN_PERSON = "claude-sonnet-5-5"  # plays the person on a plan run, unless claude_model is set
ANSWERS_WHEN_BLOCKED = 2  # how often the person helps a blocked request before it counts as blocked
COST_EVERY = 30  # seconds between looks at what the trial has cost


@task
def department(
    trials: int = 3,
    tasks: str | None = None,
    suite: str | None = None,
    minutes: int = 30,
    max_usd: float = 10,
    agent_models: bool = True,
    claude_model: str | None = None,
    plan: bool = False,
    judge_model: str = JUDGE,
    manager_skill: str | None = None,
    also_ask: str | list[str] = "",
) -> Task:
    """trials: attempts per task. tasks: comma-separated task ids. suite: regression or capability.
    minutes, max_usd: what the department may take per trial. claude_model: the model every agent uses,
    instead of the one in its file. agent_models, plan: see run_department and run_on_plan. judge_model: answers the
    questions of `llm_rubric`, unless no model runs at all. manager_skill: the folder of one more skill for the managers, to
    compare them with and without it. also_ask: a sentence that is added to every request, to compare with one that asks for more."""
    if plan and not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        raise ValueError("plan=true needs CLAUDE_CODE_OAUTH_TOKEN; `claude setup-token` creates one (evals/README.md)")
    limits = Limits(minutes, max_usd)
    more = also_ask if isinstance(also_ask, str) else ", ".join(part.strip() for part in also_ask)  # Inspect reads `a, b` as a list
    return Task(
        dataset=MemoryDataset(
            [sample(spec | {"request": f"{spec['request']}{more}"}, manager_skill=manager_skill) for spec in load_specs(tasks, suite)]
        ),
        solver=[
            setup(claude_model, manager_skill),
            run_on_plan(limits, claude_model or PLAN_PERSON) if plan else run_department(limits, agent_models),
        ],
        scorer=graders(judge_model if plan or agent_models else None),
        sandbox=("docker", str(HERE / "environment" / ("compose.plan.yaml" if plan else "compose.yaml"))),
        epochs=Epochs(trials, ["mean", f"pass_at_{trials}", f"pass_k_{trials}"]),
        fail_on_error=False,  # a broken sandbox costs one trial, not the whole run; summary.py lists it
    )


@task
def check_graders(tasks: str | None = None, judge: bool = False, judge_model: str = JUDGE) -> Task:
    """Checks the tasks, not the department, without a model: each reference solution must pass every check, doing
    nothing must fail, and each wrong solution must fail exactly the checks that task.yaml names. judge: ask the AI judge
    too, about the tasks that have an `llm_rubric`, to see that it passes the good solutions and fails the bad ones."""
    specs = [spec for spec in load_specs(tasks) if not judge or rubric(spec)]
    attempts = [sample(spec, attempt) for spec in specs for attempt in attempts_of(spec)]
    return Task(
        dataset=MemoryDataset(attempts),
        solver=[setup(), hand_in_attempt()],
        scorer=as_expected(judge_model if judge else None),
        sandbox=("docker", str(HERE / "environment" / "compose.check.yaml")),
    )


# --- tasks -------------------------------------------------------------------------------


def load_specs(only: str | None = None, suite: str | None = None) -> list[dict]:
    specs = [yaml.safe_load(path.read_text()) | {"folder": str(path.parent)} for path in sorted(TASKS.glob("*/task.yaml"))]
    wanted = only.split(",") if isinstance(only, str) else only  # Inspect reads `a,b` as a list
    if unknown := set(wanted or []) - {spec["id"] for spec in specs}:
        raise ValueError(f"unknown task ids: {', '.join(sorted(unknown))}")
    return [spec for spec in specs if (not wanted or spec["id"] in wanted) and suite in (None, spec["suite"])]


def attempts_of(spec: dict) -> list[dict]:
    reference = {"name": "reference", "fails": []} | spec.get("reference", {})
    wrong = [reference | attempt for attempt in spec.get("wrong", [])]
    return [reference, {"name": "nothing", "fails": "any"}, *wrong]


def sample(spec: dict, attempt: dict | None = None, manager_skill: str | None = None) -> Sample:
    """Each repo starts as one of evals/apps/, with the task's own files over it, and what its make_files.py makes."""
    folder = Path(spec["folder"])
    files = {}
    for repo, app in spec["repos"].items():
        for source in (APPS / app, folder / "repos" / repo):
            files |= {f"/task/repos/{repo}/{path}": to_copy(source / path) for path in files_in(source)}
    if (folder / "make_files.py").exists():
        files |= {f"/task/repos/{path}": text for path, text in runpy.run_path(str(folder / "make_files.py"))["files"]().items()}
    if manager_skill:
        skill = Path(manager_skill).resolve()
        if not (skill / "SKILL.md").is_file():
            raise ValueError(f"manager_skill: there is no SKILL.md in {skill}")
        files |= {f"{SKILLS}/{skill.name}/{path}": str(skill / path) for path in files_in(skill)}
    metadata = {"spec": spec, "folder": spec["folder"], "suite": spec["suite"]}
    name = spec["id"]
    if attempt:
        name, metadata["attempt"] = f"{name}/{attempt['name']}", attempt
    return Sample(id=name, input=spec["request"], files=files, metadata=metadata)


def to_copy(path: Path) -> str:
    """A path to a file, or its text. Now and then, copying an empty file into a sandbox hangs until it times out, so it gets a line break."""
    return str(path) if path.stat().st_size else "\n"


def files_in(folder: Path) -> list[Path]:
    return [p.relative_to(folder) for p in sorted(folder.rglob("*")) if p.is_file() and "__pycache__" not in p.parts]


# --- solvers -----------------------------------------------------------------------------


@solver
def setup(claude_model: str | None = None, manager_skill: str | None = None) -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        options = f" --model {shlex.quote(claude_model)}" if claude_model else ""
        if library := state.metadata["spec"].get("shared_library"):
            options += f" --shared-library {library}"
        if manager_skill:
            options += f" --manager-skill {SKILLS}/{Path(manager_skill).resolve().name}"
        state.metadata["start"] = json.loads((await must(f"python /opt/evals/setup_trial.py /task/repos{options}")).splitlines()[-1])
        await must(f"vd validate --path {DEPT}")
        return state

    return solve


@solver
def hand_in_attempt() -> Solver:
    """Puts a ready-made solution on main. A wrong one is laid over the reference solution, unless `on_reference` is false.
    With `fixed_later` the reference solution follows it, as a second push."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        attempt, folder = state.metadata["attempt"], Path(state.metadata["folder"])
        if attempt["name"] == "nothing":
            return state
        layers = [folder / "solution"] if attempt.get("on_reference", True) else []
        if attempt["name"] != "reference":
            layers.append(folder / "wrong" / attempt["name"])
        pushes = [layers, [folder / "solution"]] if attempt.get("fixed_later") else [layers]
        for repo in state.metadata["start"]:
            clone = f"/tmp/attempt/{repo}"
            await must(f"git clone -q {GIT}/{repo}.git {clone}")
            removed = [path.removeprefix(f"{repo}/") for path in attempt.get("removes", []) if path.startswith(f"{repo}/")]
            for push in pushes:
                for layer in push:
                    for path in files_in(layer / repo):
                        await sandbox().write_file(f"{clone}/{path}", (layer / repo / path).read_text())
                await must(
                    f"cd {clone} && rm -rf {' '.join(shlex.quote(path) for path in removed)} && git add -A && (git diff --cached --quiet || "
                    "git -c user.name=attempt -c user.email=attempt@evals commit -q -m 'Ready-made solution') && git push -q origin main"
                )
        state.metadata.update(
            outcome=attempt.get("outcome", "done"),
            questions=[{}] * attempt.get("questions", 0),
            report=attempt.get("report", ""),
            commands=attempt.get("commands", ""),
            tracked={"workers": attempt.get("workers", 0), "turns_lost": attempt.get("turns_lost", [])},
        )
        return state

    return solve


class Limits(NamedTuple):
    minutes: float
    max_usd: float


@solver
def run_department(limits: Limits, agent_models: bool = True) -> Solver:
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
            await work(state, limits, inspect_person, claude)
        return state

    return solve


@solver
def run_on_plan(limits: Limits, person_model: str) -> Solver:
    """The same as run_department, but the agents and the person run on your own Claude plan.

    Claude Code in the sandbox signs in with CLAUDE_CODE_OAUTH_TOKEN (compose.plan.yaml) and
    calls Anthropic directly, so Inspect sees no model calls. The agents can read the token: use
    this only on tasks you trust.
    """

    async def person(system_prompt: str, question: str) -> str:
        args = " ".join(shlex.quote(a) for a in (person_model, system_prompt, question))
        return await must(f"python /opt/evals/person.py {args}")

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        await work(state, limits, person)
        return state

    return solve


async def work(state: TaskState, limits: Limits, person: Person, env: str = "") -> None:
    """Start the department, send it the request, and talk to it until it ends. Then add what it did to the log."""
    await must(f"vd setup --path {DEPT} --nats {NATS}")
    start = f"{env} nohup setsid vd run --path {DEPT} --nats {NATS} --workdir /tmp/work >> {RUN_LOG} 2>&1 & echo $! > {RUN_PID}"
    await must(start)
    started = time.monotonic()
    request_id = await must(f"python /opt/evals/channel.py send {shlex.quote(state.input_text)}")
    await must(f"nohup python /opt/evals/channel.py watch {request_id} > {OUTBOX} 2> /tmp/watch.log &")
    talk = Conversation(state, request_id, person)
    crash = Crash(request_id, start, **state.metadata["spec"]["crash"]) if "crash" in state.metadata["spec"] else None
    outcome = await talk.until_it_ends(limits, crash)
    if crash and not crash.is_over:
        raise RuntimeError(f"the request ended {outcome} before the crash that this task is about")
    seconds = round(time.monotonic() - started)

    _, status = await sh(f"vd status {request_id} --path {DEPT} --nats {NATS}")
    found = json.loads(await must(f"python /opt/evals/report.py {RUN_LOG} {request_id}"))
    tracked = {"seconds": seconds, "questions": len(talk.questions)} | found["tracked"]
    state.metadata.update(outcome=outcome, questions=talk.questions, report=talk.report, tracked=tracked, commands=found["commands"])
    transcript().info(f"Outcome: {outcome}\n\n{talk.report}\n\n{status}", source="department")
    if crash:
        tracked["turns_lost"] = crash.turns_lost
        state.metadata["commands"] += "\n(The agents were killed once, so commands from before that can be missing here.)"
    transcript().info(json.dumps(tracked, indent=2), source="tracked")
    transcript().info(found["run_log"], source="vd run log (last 20 kB)")
    for name, text in found["sessions"].items():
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


class Crash:
    """What a full memory or a restarted computer does: once `workers` agents are at work, and `seconds` later still are, the
    department and all of its agents are killed at once, and started again."""

    def __init__(self, request_id: str, start: str, workers: int, seconds: float):
        self.request_id, self.start, self.workers, self.seconds = request_id, start, workers, seconds
        self.since: float | None = None
        self.is_over = False
        self.turns_lost: list[int] = []  # for each worker that was at work

    async def maybe(self) -> None:
        if self.is_over:
            return
        at_work = int((await must(f"python /opt/evals/channel.py at-work {self.request_id}")).splitlines()[-1])
        if at_work < self.workers:
            self.since = None
            return
        self.since = self.since or time.monotonic()
        if time.monotonic() - self.since >= self.seconds:
            await must(f"kill -9 -- -$(cat {RUN_PID})")
            self.turns_lost = json.loads((await must(f"python /opt/evals/channel.py turns-lost {self.request_id}")).splitlines()[-1])
            await must(self.start)
            self.is_over = True
            note = f"Killed the department while {at_work} workers were at work, and started it again. Turns lost: {self.turns_lost}"
            transcript().info(note, source="crash")


class Conversation:
    """The person's side of one request: answers questions, sends the follow-ups, and keeps the department's last report."""

    def __init__(self, state: TaskState, request_id: str, person: Person):
        spec = state.metadata["spec"]
        facts = f"\nWhat you know:\n{spec['person']}\n" if spec.get("person") else ""
        self.system_prompt = PERSON.format(request=state.input_text, facts=facts)
        self.request_id, self.person = request_id, person
        self.follow_ups = list(spec.get("follow_ups", []))
        ends = [grader["expect"].get("outcome") for grader in spec["graders"] if grader["type"] == "state_check"]
        self.answers_left = 0 if "blocked" in ends else ANSWERS_WHEN_BLOCKED
        self.questions: list[dict] = []
        self.report = self.told = ""  # what the request ended with, and what the manager last said without a question

    async def until_it_ends(self, limits: Limits, crash: Crash | None = None) -> str:
        """Returns done or blocked, as the department reported it, or timeout or over_budget."""
        seen, cost_seen = 0, time.monotonic()
        deadline = time.monotonic() + limits.minutes * 60
        while time.monotonic() < deadline:
            await anyio.sleep(5)
            _, text = await sh(f"cat {OUTBOX} 2>/dev/null")
            lines = text.splitlines()
            for line in lines[seen:]:
                if outcome := await self.read(json.loads(line)):
                    return outcome
            seen = len(lines)
            if crash:
                await crash.maybe()
            if not (await sh(f"kill -0 $(cat {RUN_PID})"))[0]:
                raise RuntimeError(f"`vd run` stopped by itself:\n{(await sh(f'tail -c 3000 {RUN_LOG}'))[1]}")
            if time.monotonic() - cost_seen > COST_EVERY:
                cost_seen = time.monotonic()
                if float((await must(f"python /opt/evals/channel.py cost {self.request_id}")).splitlines()[-1]) >= limits.max_usd:
                    return "over_budget"
        return "timeout"

    async def read(self, env: dict) -> str | None:
        """Returns the outcome when this message ends the request."""
        if env["type"] == "human.question":
            if env["payload"].get("expects_reply"):
                await self.answer(env, env["payload"]["text"])
            else:
                self.told = env["payload"]["text"]
            return None
        if env["type"] not in ("task.done", "task.blocked") or env["to"] != "human":
            return None
        self.report = env["payload"].get("summary") or self.told  # it can have said everything in a message before
        if env["type"] == "task.blocked":
            if not self.answers_left:
                return "blocked"
            self.answers_left -= 1
            await self.answer(env, self.report)
            return None
        if not self.follow_ups:
            return "done"
        await self.reply(self.request_id, self.follow_ups.pop(0))
        return None

    async def answer(self, env: dict, question: str) -> None:
        answer = await self.person(self.system_prompt, question)
        self.questions.append({"from": env["from"], "question": question, "answer": answer})
        await self.reply(env["reply_to"], answer)

    async def reply(self, to: str, text: str) -> None:
        await must(f"python /opt/evals/channel.py reply {shlex.quote(to)} {shlex.quote(text)}")
