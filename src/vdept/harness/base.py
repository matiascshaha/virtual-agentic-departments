"""The harness runs the agent loop around the model. The runner owns the bus, git and routing.

The Claude Agent SDK harness ships first; the scripted harness drives tests without a model.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..department.config import AgentSpec
from ..records.sessions import AgentSession


class ToolError(Exception):
    """Raised by a tool handler to refuse a call; the agent sees the message as an error."""


ToolHandler = Callable[[dict[str, Any]], Awaitable[str]]


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    handler: ToolHandler


@dataclass
class HarnessRequest:
    agent: AgentSpec
    system_prompt: str
    prompt: str
    cwd: Path
    session_id: str
    resume: bool
    tools: list[ToolSpec]
    max_budget_usd: float
    timeout_s: float
    env: dict[str, str] = field(default_factory=dict)
    skills: Path | None = None  # a folder with the agent's skills in skills/<name>/ (R10)
    new_mail: Callable[[], Awaitable[str]] | None = None  # asked after each tool call and before the run ends (R45)
    session: AgentSession | None = None  # where the session is saved and resumed from (R32)


@dataclass
class PlanLimit:
    """The usage limit of the Claude plan stopped a run. Trying again before it resets does not help."""

    resets_at: float | None = None  # seconds since 1970; None when Claude did not say


@dataclass
class HarnessResult:
    text: str
    cost_usd: float | None = None  # None when unknown
    is_error: bool = False
    error: str | None = None
    limit: PlanLimit | None = None  # when that is what stopped it
    timed_out: bool = False


@dataclass
class Question:
    """One question, answered in a fixed shape. With ``can_read`` it can open the files in ``cwd``, and nothing else."""

    prompt: str
    system_prompt: str
    cwd: Path
    answer_schema: dict[str, Any]
    model: str
    effort: str
    max_budget_usd: float
    timeout_s: float
    can_read: bool = True


@dataclass
class Answer:
    value: dict[str, Any] | None
    cost_usd: float | None = 0.0
    error: str | None = None
    limit: PlanLimit | None = None
    came: bool = True  # False when Claude could not be reached or took too long, so that trying again later may help


class Harness(Protocol):
    async def run(self, request: HarnessRequest) -> HarnessResult: ...

    async def ask(self, question: Question) -> Answer: ...


def schema(properties: dict[str, dict[str, Any]], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required if required is not None else list(properties),
        "additionalProperties": False,
    }
