"""Days are text such as 2026-01-31 and months are text such as 2026-01, so that they sort by themselves."""

import calendar
import datetime
import re


def day(text: str) -> str:
    """The same text, or a ValueError when there is no such day."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"{text!r} is not a day such as 2026-01-31")
    return datetime.date.fromisoformat(text).isoformat()


def month(text: str) -> str:
    """The same text, or a ValueError when there is no such month."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", text):
        raise ValueError(f"{text!r} is not a month such as 2026-01")
    return day(f"{text}-01")[:7]


def later(month: str, count: int) -> str:
    """The month that is `count` months later, or earlier when it is below zero."""
    months = int(month[:4]) * 12 + int(month[5:]) - 1 + count
    return f"{months // 12:04}-{months % 12 + 1:02}"


def between(first: str, last: str) -> int:
    """How many months after `first` the month `last` is."""
    return (int(last[:4]) - int(first[:4])) * 12 + int(last[5:]) - int(first[5:])


def days(month: str) -> int:
    """How many days a month has."""
    return calendar.monthrange(int(month[:4]), int(month[5:]))[1]


def name(month: str) -> str:
    """January 2026"""
    return datetime.date.fromisoformat(f"{month}-01").strftime("%B %Y")
