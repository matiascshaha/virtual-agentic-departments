"""Asking Claude the questions of one review, within its budget."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from ...department.config import AgentSpec
from ...harness.base import Answer, PlanLimit, Question

UNKNOWN_RESET = timedelta(hours=1)  # when Claude does not say how long its usage limit lasts
TAGS = "project_rules|review_rules|risk_tiers|pull_request_title|pull_request_description|files|diff|lock_file_diff|"
TAGS += "new_since_last_review|reported_findings|posted_before|open_findings"
FORGED_TAG = re.compile(rf"<(?=\s*/?\s*(?:{TAGS})\b)", re.IGNORECASE)


class ReviewFailed(Exception):
    pass


class RetryWontHelp(ReviewFailed):
    pass


class LimitReached(ReviewFailed):
    """The usage limit of the Claude plan. Asking again works once it resets."""

    def __init__(self, limit: PlanLimit):
        now = datetime.now(UTC)
        self.until = datetime.fromtimestamp(limit.resets_at, UTC) if limit.resets_at else now + UNKNOWN_RESET
        super().__init__(f"the Claude plan's usage limit is reached until {self.until:%Y-%m-%d %H:%M} UTC")


Ask = Callable[[Question], Awaitable[Answer]]


class Asker:
    def __init__(self, ask: Ask, folder: Path, agent: AgentSpec, max_usd: float | None = None):
        self.ask_model, self.folder, self.agent = ask, folder, agent
        self.max_usd = agent.header.max_budget_usd if max_usd is None else max_usd
        self.own_spending = 0.0
        self.parts: list[Asker] = []

    @property
    def spent_usd(self) -> float:
        return self.own_spending + sum(part.spent_usd for part in self.parts)

    def split_budget(self, *shares: float) -> list[Asker]:
        left = self.max_usd - self.spent_usd
        parts = [Asker(self.ask_model, self.folder, self.agent, left * share) for share in shares]
        self.parts += parts
        return parts

    async def ask[Shape: BaseModel](self, question: str, shape: type[Shape], effort: str = "") -> Shape:
        """With the agent's own effort, unless the question is an easy one."""
        left = self.max_usd - self.spent_usd
        if left <= 0:
            raise RetryWontHelp("the review reached its budget before it finished")
        self.own_spending += left
        answer = await self.ask_model(
            Question(
                prompt=question,
                system_prompt=f"{prompt('system').strip()}\n\n{self.agent.prompt.strip()}".strip(),
                cwd=self.folder,
                answer_schema=shape.model_json_schema(),
                model=self.agent.header.model,
                effort=effort or self.agent.header.effort,
                max_budget_usd=left,
                timeout_s=self.agent.header.timeout_minutes * 60,
            )
        )
        if answer.cost_usd is not None:
            self.own_spending += answer.cost_usd - left
        if answer.limit:
            raise LimitReached(answer.limit)
        if answer.error and "budget" in answer.error:
            raise RetryWontHelp(f"a question reached its share of the budget (${left:.2f}): {answer.error}")
        if answer.error or answer.value is None:
            raise ReviewFailed(answer.error or "Claude ended without an answer")
        try:
            return shape.model_validate(answer.value)
        except ValidationError as e:
            raise ReviewFailed(f"Claude answered in the wrong shape: {e}") from e


async def together(*questions: Coroutine[Any, Any, Any]) -> list[Any]:
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(question) for question in questions]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from failed
    return [task.result() for task in tasks]


def prompt(name: str) -> str:
    return files("vdept.reviewer.review").joinpath("prompts", f"{name}.md").read_text()


def tagged(tag: str, text: str) -> str:
    return f"<{tag}>\n{FORGED_TAG.sub('&lt;', text)}\n</{tag}>"
