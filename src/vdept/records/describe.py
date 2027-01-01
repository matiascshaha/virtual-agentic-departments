"""The records in words: for the people and the managers who look at them."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .base import PERSON, Message, Run

# What the Slack channel adds to a request, so that its agent knows more than the person wrote.
ADDED = re.compile(r"\n\n(?:Earlier in this Slack |\(Started fresh\.\)|\(This is a side question |\(This was written in a Slack thread )")


def duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes = int(seconds // 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def cost(runs: Iterable[Run]) -> str:
    """What is known of it. A run that is still going, or that crashed, adds nothing."""
    known = [run.cost_usd for run in runs if run.cost_usd is not None]
    return f"${sum(known):.2f}" if known else "-"


def without_cost(runs: Iterable[Run]) -> int:
    return sum(run.cost_usd is None for run in runs)


def first_line(text: str, length: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= length else line[: length - 3] + "..."


def asked_for(text: str, length: int) -> str:
    """What the person wrote, of a request's text, on one line."""
    return first_line(ADDED.split(text, maxsplit=1)[0], length)


def open_questions(messages: Iterable[Message]) -> dict[str, str]:
    """Agent id to what it asked the person, until the person writes to it."""
    questions: dict[str, str] = {}
    for message in messages:
        if message.recipient == PERSON and message.expects_reply:
            questions[message.sender] = message.text
        elif message.can_answer:
            questions.pop(message.recipient, None)
    return questions
