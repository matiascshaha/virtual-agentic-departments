"""What the person sees of a request while it is worked on (R67): one message in its thread, which the Slack adapter keeps up to date.

It comes from the records, so it costs no model run: the steps in the manager's plan, and how the agents that own them stand.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field, replace
from typing import Any

from ..records.base import Member, Overview, Pull, Step
from ..records.describe import duration, first_line

MOST_STEPS = 25
LONGEST_STEP = 80  # characters, so all of them fit in one Slack block
STOP = "stop"  # the button's id
TITLES = {"working": "On it", "blocked": "Waiting for you", "stopped": "Stopped", "done": "Done"}
HOW_TO = "Write in this thread to add something. To stop the work, write _stop_."


@dataclass
class Checklist:
    state: str  # working, blocked, stopped or done
    project: str
    steps: list[Step] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)  # step name to the pull request that waits to be merged
    paused_for: float = 0.0

    @property
    def title(self) -> str:
        return f"Paused, tries again in {duration(self.paused_for)}" if self.is_paused else TITLES[self.state]

    @property
    def is_paused(self) -> bool:
        return self.state == "working" and self.paused_for > 60

    def text(self) -> str:
        """For a notification, and for a screen reader."""
        done = sum(step.status == "done" for step in self.steps)
        return f"{self.title}: {self.project}" + (f", {done} of {len(self.steps)} done" if self.steps else "")

    def blocks(self, request_id: str, can_tap: bool) -> list[dict[str, Any]]:
        lines = [f"*{self.title}* in {_escaped(self.project)}"]
        if self.steps:
            lines += [self._line(step) for step in self.steps[:MOST_STEPS]]
            if more := len(self.steps) - MOST_STEPS:
                lines += [f"and {more} more"] if more > 0 else []
        elif self.state == "working":
            lines.append("✱ *Reading what you wrote*")
        section: dict[str, Any] = {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}}
        if self.state != "working":
            return [section]
        if can_tap:
            section["accessory"] = {
                "type": "button",
                "action_id": STOP,
                "value": request_id,
                "text": {"type": "plain_text", "text": "Stop"},
            }
        return [section, {"type": "context", "elements": [{"type": "mrkdwn", "text": HOW_TO}]}]

    def _line(self, step: Step) -> str:
        name = _escaped(first_line(step.name, LONGEST_STEP)).replace("*", "")
        link = self.links.get(step.name)
        if self.state == "done" or step.status == "done":
            return f"✓ {name}"
        if step.status == "working":
            return (f"✱ *{name}*" if self.state == "working" else f"✱ {name}") + (f" (<{link}|waiting to be merged>)" if link else "")
        return f"○ {name}"


def of(overview: Overview, project: str, before: list[str], has_question: bool) -> Checklist:
    """``before`` names the steps that were done when the person wrote again: those are from earlier work."""
    [request] = overview.requests
    members = overview.members
    boss = next(member for member in members if member.agent.manager_id is None)
    steps = boss.agent.steps or [
        Step(m.agent.name, "to do", m.agent.id) for m in members if m.agent.manager_id == boss.agent.id and m.agent.name
    ]
    owners = [next((m for m in members if m is not boss and _owns(m, step)), None) for step in steps]
    left = [owner.agent.id for step, owner in zip(steps, owners, strict=True) if owner and step.status != "done"]
    shown, links = [], {}
    for step, owner in zip(steps, owners, strict=True):
        pull = owner and next((p for p in overview.open_pulls if p.agent_id == owner.agent.id), None)
        step = replace(step, status=_status(step, owner, pull, has_more=owner is not None and left.count(owner.agent.id) > 1))
        if step.status == "done" and step.name in before:
            continue
        shown.append(step)
        if pull:
            links[step.name] = pull.url
    state = request.status if request.status in TITLES else "working"
    if state == "working" and has_question and not any(m.agent.machine and m.runs and m.runs[-1].result is None for m in members):
        state = "blocked"
    return Checklist(state, project, shown, links, overview.paused_for)


def is_one(text: str, project: str) -> bool:
    """Whether a message of ours is a checklist, by the text that goes with it."""
    return bool(re.match(rf"(?:{'|'.join(TITLES.values())}|Paused, tries again in [^:]+): {re.escape(project)}(?:,|$)", text))


def _owns(member: Member, step: Step) -> bool:
    agent = member.agent
    return bool(re.search(rf"(?<![\w-]){re.escape(agent.id)}(?![\w-])", step.owner)) or bool(
        agent.name and agent.name in (step.owner, step.name)
    )


def _status(step: Step, owner: Member | None, pull: Pull | None, has_more: bool) -> Any:
    """The plan is only as new as its manager's last turn, so an agent's own state counts for more. But when it has more than one step
    left, only the plan knows which one it finished."""
    if owner is None or step.status == "done":
        return step.status
    if owner.is_open:
        return "to do" if owner.task.status == "waiting" else "working"
    if pull or owner.agent.status != "done":
        return "working"
    return "to do" if has_more and step.status == "to do" else "done"


def _escaped(text: str) -> str:
    return html.escape(text, quote=False)
