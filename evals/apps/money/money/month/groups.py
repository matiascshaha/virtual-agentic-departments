from collections import Counter

from .. import amounts, categories, month as months


def lines(entries: list[dict], month: str) -> list[str]:
    """What was spent in each category, the most first."""
    spent: Counter[str] = Counter()
    for entry in months.of(entries, month):
        if entry["cents"] < 0:
            spent[categories.of(entry["text"])] -= entry["cents"]
    return [f"  {category}: {amounts.show(cents)}" for category, cents in spent.most_common()]
