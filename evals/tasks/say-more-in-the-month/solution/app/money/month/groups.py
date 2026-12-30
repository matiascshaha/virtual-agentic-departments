from collections import Counter

from .. import amounts, categories
from .. import month as months


def lines(entries: list[dict], month: str) -> list[str]:
    """What was spent in each category, the most first, and its share of everything spent."""
    spent: Counter[str] = Counter()
    for entry in months.of(entries, month):
        if entry["cents"] < 0:
            spent[categories.of(entry["text"])] -= entry["cents"]
    return [f"  {category}: {amounts.show(cents)}, {_percent(cents, spent.total())}%" for category, cents in spent.most_common()]


def _percent(part: int, whole: int) -> int:
    """Whole percent, a half rounded up."""
    return (200 * part + whole) // (2 * whole)
