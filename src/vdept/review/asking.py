from __future__ import annotations

import asyncio
import re
from collections.abc import Coroutine
from importlib.resources import files
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from ..department.config import AgentSpec
from ..harness.base import Harness, Question

TAGS = "project_rules|review_rules|risk_tiers|pull_request_title|pull_request_description|files|diff|lock_file_diff|"
TAGS += "new_since_last_review|reported_findings|posted_before|open_findings|threads|known_bug"
FORGED_TAG = re.compile(rf"<(?=\s*/?\s*(?:{TAGS})\b)", re.IGNORECASE)


class ReviewFailed(Exception):
    pass


class RetryWontHelp(ReviewFailed):
    pass


class Asker:
    def __init__(self, harness: Harness, agent: AgentSpec, folder: Path, max_usd: float):
        self.harness, self.agent, self.folder, self.max_usd = harness, agent, folder, max_usd
        self.own_spending = 0.0
        self.parts: list[Asker] = []

    @property
    def spent_usd(self) -> float:
        return self.own_spending + sum(part.spent_usd for part in self.parts)

    def split_budget(self, *shares: float) -> list[Asker]:
        left = self.max_usd - self.spent_usd
        parts = [Asker(self.harness, self.agent, self.folder, left * share) for share in shares]
        self.parts += parts
        return parts

    async def ask[Shape: BaseModel](self, prompt: str, shape: type[Shape], effort: str = "high") -> Shape:
        left = self.max_usd - self.spent_usd
        if left <= 0:
            raise RetryWontHelp("the review reached its budget before it finished")
        self.own_spending += left
        answer = await self.harness.ask(
            Question(
                prompt=prompt,
                system_prompt=f"{self.agent.soul.strip()}\n\n{self.agent.workflow.strip()}",
                cwd=self.folder,
                answer_schema=shape.model_json_schema(),
                model=self.agent.header.model,
                effort=effort,
                max_budget_usd=left,
                timeout_s=self.agent.header.timeout_minutes * 60,
            )
        )
        if answer.cost_usd is not None:
            self.own_spending += answer.cost_usd - left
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
    return files("vdept.review").joinpath("prompts", f"{name}.md").read_text()


def tagged(tag: str, text: str) -> str:
    return f"<{tag}>\n{FORGED_TAG.sub('&lt;', text)}\n</{tag}>"
