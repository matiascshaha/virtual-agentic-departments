"""The status command (R36): what the department is doing, read from the events topic."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field

from ..backends.base import Bus
from ..messages.envelope import Event
from ..messages.naming import Names


@dataclass
class JobStatus:
    job: str
    agent: str
    state: str = "started"
    cost_usd: float = 0.0
    tasks: int = 0
    last: str = ""
    at: str = ""


@dataclass
class Snapshot:
    jobs: dict[str, JobStatus] = field(default_factory=dict)

    def add(self, e: Event) -> None:
        s = self.jobs.setdefault(e.job, JobStatus(job=e.job, agent=e.agent))
        s.cost_usd += e.cost_usd
        s.at = e.at
        if e.summary:
            s.last = e.summary
        if e.type != "turn":
            s.state = e.type
        if e.type in ("done", "blocked", "failed"):
            s.tasks += 1

    @property
    def total_cost(self) -> float:
        return sum(s.cost_usd for s in self.jobs.values())

    def cost_by(self, key: str) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in self.jobs.values():
            k = s.agent if key == "agent" else s.job.split("/", 1)[0]
            out[k] = out.get(k, 0.0) + s.cost_usd
        return dict(sorted(out.items()))


async def snapshot(bus: Bus, names: Names, quiet_for: float = 1.0) -> Snapshot:
    """Read every event so far; stop once none has arrived for ``quiet_for`` seconds."""
    snap = Snapshot()
    stream = bus.subscribe(names.events, from_start=True)
    with contextlib.suppress(TimeoutError, StopAsyncIteration):
        while True:
            data = await asyncio.wait_for(anext(stream), quiet_for)
            snap.add(Event.from_bytes(data))
    with contextlib.suppress(Exception):
        await stream.aclose()
    return snap


def render(snap: Snapshot) -> str:
    if not snap.jobs:
        return "No activity yet."
    rows = sorted(snap.jobs.values(), key=lambda s: s.at, reverse=True)
    width = max([44, *(len(s.job) for s in rows)])
    lines = [f"{'JOB':<{width}} {'STATE':<8} {'TASKS':>5} {'COST':>9}  LAST"]
    for s in rows:
        last = s.last.replace("\n", " ")[:60]
        lines.append(f"{s.job:<{width}} {s.state:<8} {s.tasks:>5} {f'${s.cost_usd:.2f}':>9}  {last}")
    lines.append("")
    lines.append("Cost by request: " + ", ".join(f"{k} ${v:.2f}" for k, v in snap.cost_by("request").items()))
    lines.append("Cost by agent:   " + ", ".join(f"{k} ${v:.2f}" for k, v in snap.cost_by("agent").items()))
    lines.append(f"Total: ${snap.total_cost:.2f} (client-side estimates)")
    return "\n".join(lines)
