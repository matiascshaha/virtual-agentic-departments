import datetime

from .. import amounts
from .. import month as months


def lines(entries: list[dict], month: str) -> list[str]:
    """What came in and what went out, and how much more or less that is than the month before."""
    before = (datetime.date.fromisoformat(f"{month}-01") - datetime.timedelta(days=1)).strftime("%Y-%m")
    return [_line(name, sign, entries, month, before) for name, sign in (("In", 1), ("Out", -1))]


def _line(name: str, sign: int, entries: list[dict], month: str, before: str) -> str:
    now, then = _sum(entries, month, sign), _sum(entries, before, sign)
    change = f"{'+' if now >= then else ''}{amounts.show(now - then)}"
    return f"{name}: {amounts.show(now)} ({change})"


def _sum(entries: list[dict], month: str, sign: int) -> int:
    return sum(max(entry["cents"] * sign, 0) for entry in months.of(entries, month))
