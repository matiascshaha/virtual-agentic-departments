"""A manager's view of the agents it started, from the records (R48)."""

from __future__ import annotations

from ..records.base import Member
from ..records.describe import cost, duration, first_line


def describe(member: Member, with_result: bool = False) -> str:
    agent, runs = member.agent, member.runs
    line = (
        f"- {agent.id}: {agent.role}{f', {agent.name}' if agent.name else ''} ({'open' if member.is_open else 'finished'}): {member.state}"
    )
    if runs and runs[-1].result is None and agent.machine:
        line += f" for {duration(runs[-1].seconds)}"
    if runs:
        line += f"; {len(runs)} run{'s' if len(runs) > 1 else ''}, cost {cost(runs)}"
    if runs and runs[-1].error and member.is_open:
        line += f"; its last run failed: {first_line(runs[-1].error, 200)}"
    if with_result and member.task.result:
        line += f"\n  Last report: {first_line(member.task.result, 300)}"
    return line
