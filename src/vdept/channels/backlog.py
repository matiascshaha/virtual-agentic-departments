"""The backlog's commands (R61), the same in Slack and in the terminal. No model reads them."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from ..backends.base import Backend
from ..department.config import Project
from ..messages.naming import Names
from ..records.base import Goal
from ..records.describe import first_line
from ..runtime.backlog import full, standing, waits_for

GOAL = r"(?:goal\s+)?#?(\d+)"
COMMANDS = {
    "list": r"(?:list)?",
    "add": r"add\b:?\s*(.+)",
    "change": rf"change\s+{GOAL}:?\s+(.+)",
    "move": rf"move\s+{GOAL}\s+(?:to\s+)?(\d+)",
    "remove": rf"remove\s+{GOAL}",
}


@dataclass
class Command:
    name: str
    args: tuple[str, ...]


def after_the_word(text: str) -> str | None:
    """What follows the word "backlog" at the start of a message, or None when it does not start with it."""
    text = text.strip()
    if text.startswith("`"):
        text = text.strip("`").strip()  # copied from one of our answers
    match = re.match(r"backlog(?=[\s:]|$)(.*)", text, re.IGNORECASE | re.DOTALL)
    return match and match[1].strip()


def parse(words: str) -> Command | None:
    """``words`` is what follows "backlog". After a colon comes a goal, word for word, unless it is one of the other commands."""
    has_colon = words.startswith(":")
    words = words.removeprefix(":").strip()
    for name, pattern in COMMANDS.items():
        match = re.fullmatch(pattern, words, re.IGNORECASE | re.DOTALL)
        if match and not (has_colon and name == "add"):
            return Command(name, match.groups())
    return Command("add", (words,)) if has_colon else None


@dataclass
class BacklogCommands:
    backend: Backend
    project: Project
    managers: Collection[str]
    start: str = "backlog"  # how a command starts where the person writes it

    async def answer(self, command: Command | None, conversation: str | None = None, source: str | None = None) -> str | None:
        """Do it and say how it went. None when the message ``source`` has added its goal already."""
        records = self.backend.records
        if command is None:
            return self.help()
        if command.name == "list":
            return await self.show()
        if command.name == "add":
            goal = await records.add_goal(command.args[0].strip(), conversation, source)
            return goal and await self._added(goal)
        number = int(command.args[0])
        if command.name == "remove":
            goal = await records.remove_goal(number)
            if goal and goal.request_id:
                return f"Goal {number} is off the list and holds up no other goal. Its work goes on as `{goal.request_id}`."
            return f"Goal {number} is removed: {first_line(goal.text, 100)}" if goal else self._unknown(number)
        if command.name == "change":
            done, said = await records.change_goal(number, command.args[1].strip()), f"Goal {number} is changed."
        else:
            done, said = await records.move_goal(number, max(1, int(command.args[1]))), f"Goal {number} is moved."
        return f"{said}\n\n{await self.show()}" if done and command.name == "move" else said if done else self._unknown(number)

    def help(self) -> str:
        return "\n".join(
            [
                "The backlog is the list of goals that VD works through by itself. You can write:",
                f"- `{self.start}` to see it",
                f"- `{self.start} add <goal>`",
                f"- `{self.start} change 12 <goal>`",
                f"- `{self.start} move 12 1` to make goal 12 the next one",
                f"- `{self.start} remove 12`",
            ]
        )

    def _unknown(self, number: int) -> str:
        return f"No goal {number} is waiting. A goal that has started cannot be changed or moved. `{self.start}` shows the list."

    def _off(self) -> list[str]:
        return [] if self.project.backlog else ["The backlog is off: no goal starts until project.yaml has a `backlog` (see the README)."]

    async def _added(self, goal: Goal) -> str:
        waiting = [other.number for other in await self.backend.records.goals() if other.request_id is None]
        place = waiting.index(goal.number) + 1 if goal.number in waiting else 1
        said = f"Added as goal {goal.number}, " + ("the next one." if place == 1 else f"number {place} in line.")
        if place > 1:
            said += f" To make it the next one: `{self.start} move {goal.number} 1`."
        return "\n".join([said, *self._off()])

    async def show(self) -> str:
        records = self.backend.records
        now = await standing(self.backend, Names(self.project.project), self.managers)
        lines = self._off()
        if now.at_work:
            lines += ["At work:", *(f"- {_line(goal)}" for goal in now.at_work)]
        if now.waiting_for_person:
            lines.append("Waits for you:")
            for goal in now.waiting_for_person:
                overview, messages = await records.overview(goal.request_id), await records.messages([goal.request_id])
                lines.append(f"- {_line(goal)}\n  {waits_for(goal.request_id, overview, messages)}")
        if now.next:
            lines += ["Next:", *(f"{place}. {_line(goal)}" for place, goal in enumerate(now.next, 1))]
        if not (now.at_work or now.waiting_for_person or now.next):
            lines.append(f"The backlog is empty. Add a goal with `{self.start} add <goal>`.")
        reason = full(now, self.project.backlog) if self.project.backlog else ""
        if limit := self.project.daily_limit:
            spent = await records.spent_today(limit.time_zone)
            lines.append(f"Spent today: ${spent:.2f} of ${limit.usd:.2f} (estimates at API prices).")
            if spent >= limit.usd:
                reason = f"today's limit is reached. It goes on after midnight ({limit.time_zone})"
        if now.next and reason:
            lines.append(f"No goal starts now: {reason}.")
        return "\n".join(lines)


def _line(goal: Goal) -> str:
    return f"goal {goal.number}: {first_line(goal.text, 100)}" + (f" (`{goal.request_id}`)" if goal.request_id else "")
