"""The report of one month. Each part of it has a module of its own."""

import datetime

from . import groups, largest, sums

PARTS = [sums, groups, largest]


def lines(entries: list[dict], month: str) -> list[str]:
    title = datetime.date.fromisoformat(f"{month}-01").strftime("%B %Y")
    if not any(entry["cents"] < 0 for entry in of(entries, month)):
        return [title, "Nothing in this month."]
    return [title, *(line for part in PARTS for line in part.lines(entries, month))]


def of(entries: list[dict], month: str) -> list[dict]:
    return [entry for entry in entries if entry["date"].startswith(month)]
