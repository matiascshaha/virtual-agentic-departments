"""Runs in words: for `vd status` and for a manager that looks at its agents."""

from __future__ import annotations

from collections.abc import Iterable

from .base import Run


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
