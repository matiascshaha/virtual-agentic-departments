"""A harness that runs Python scripts instead of a model, for tests and dry runs.

Each agent name maps to an async script ``script(request, call) -> str`` where
``call(tool_name, **args)`` invokes one of the request's built-in tools.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from .base import Answer, HarnessRequest, HarnessResult, Question, ToolError

Call = Callable[..., Awaitable[str]]
Script = Callable[[HarnessRequest, Call], Awaitable[str]]
AnswerScript = Callable[[Question], dict[str, Any]]


class ScriptedHarness:
    def __init__(self, scripts: dict[str, Script], cost_per_run: float = 0.01, answers: AnswerScript | None = None):
        self.scripts, self.answers = scripts, answers
        self.cost_per_run = cost_per_run
        self.calls: list[tuple[str, str]] = []  # (agent, prompt)

    async def run(self, request: HarnessRequest) -> HarnessResult:
        name = request.agent.name
        self.calls.append((name, request.prompt))
        tools = {t.name: t for t in request.tools}

        async def call(tool_name: str, **args: Any) -> str:
            try:
                text = await tools[tool_name].handler(args)
            except ToolError as e:
                text = f"ERROR: {e}"
            mail = await request.new_mail() if request.new_mail else ""
            return f"{text}\n\n{mail}" if mail else text

        script = self.scripts.get(name)
        if script is None:
            return HarnessResult(text="", is_error=True, error=f"no script for {name}")
        try:
            text = await script(request, call)
        except Exception as e:  # a failing script is a failed run, as a crashed model call would be
            return HarnessResult(text="", cost_usd=self.cost_per_run, is_error=True, error=f"{type(e).__name__}: {e}")
        return HarnessResult(text=text, cost_usd=self.cost_per_run)

    async def ask(self, question: Question) -> Answer:
        if self.answers is None:
            return Answer(None, error="no script for questions")
        try:
            return Answer(self.answers(question), self.cost_per_run)
        except Exception as e:
            return Answer(None, self.cost_per_run, f"{type(e).__name__}: {e}")
