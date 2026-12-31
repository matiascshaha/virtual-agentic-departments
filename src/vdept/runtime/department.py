"""Load a department and run its agents in one process (local runs, and each pod's entrypoint)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from ..backends.base import Backend
from ..department.registry import compile_registry, write_registry
from ..department.validate import Issue, validate
from ..harness.base import Harness
from ..reviewer.runner import ReviewerRunner
from .manager import ManagerRunner
from .shared import Runtime
from .worker import WorkerRunner

RUNNERS = {"manager": ManagerRunner, "worker": WorkerRunner, "reviewer": ReviewerRunner}


class InvalidDepartment(Exception):
    def __init__(self, issues: list[Issue]):
        self.issues = issues
        super().__init__("\n".join(str(i) for i in issues))


def load_runtime(root: Path, backend: Backend, harness: Harness, workdir: Path, **kwargs) -> Runtime:
    """Validate the department (R26), compile its registry (R28) and build the runtime."""
    dept, issues = validate(root)
    if dept is None:
        raise InvalidDepartment(issues)
    registry = compile_registry(dept.project, dept.agents)
    write_registry(root, registry)
    return Runtime(
        root=root, project=dept.project, agents=dept.agents, registry=registry, backend=backend, harness=harness, workdir=workdir, **kwargs
    )


def start(rt: Runtime, stop: asyncio.Event, roles: list[str] | None = None, copies: int | None = 1) -> list[asyncio.Task]:
    """Start ``copies`` runners for each role (all roles by default). None is as many as can be at work: a worker's runner does one
    task at a time, and a manager's runs any number of managers. There is only one reviewer."""
    tasks = []
    for name in roles or list(rt.agents):
        agent = rt.agents[name]
        most = rt.registry.limits.max_agents if agent.header.kind == "worker" else 1
        for _ in range(most if copies is None or agent.is_reviewer else copies):
            runner = RUNNERS[agent.header.kind](rt, agent)
            tasks.append(asyncio.create_task(runner.run_forever(stop), name=f"{name}-runner"))
    return tasks
