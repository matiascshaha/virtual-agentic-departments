"""What `budget month`, `day`, `runs-out`, `year` and `suggest` print."""

import argparse

from ... import amounts, dates
from .spending import Budget


def month(budget: Budget, args: argparse.Namespace) -> list[str]:
    month, rows = args.month, []
    for category in budget.categories(month):
        cents = [budget.setting(category, month)["cents"], budget.carried(category, month), budget.moved(category, month)]
        rows.append((category, *cents, budget.spent_in(category, month), budget.left(category, month)))
    if not rows:
        return ["No budget yet."]
    total = [sum(column) for column in list(zip(*rows, strict=True))[1:]]
    others = sum(cents for day, category, cents in budget.spent if day.startswith(month) and category not in budget.categories(month))
    return [
        dates.name(month),
        _line("category", "budget", "carried", "moved", "spent", "left"),
        *(_line(name, *map(amounts.show, cents)) for name, *cents in rows),
        _line("Total", *map(amounts.show, total)),
        *([f"Not in the budget: {amounts.show(others)}"] if others else []),
    ]


def _line(name: str, *columns: str) -> str:
    return f"{name:<12}" + "".join(f"{column:>12}" for column in columns)


def day(budget: Budget, args: argparse.Namespace) -> list[str]:
    month, number = args.day[:7], int(args.day[8:])
    days, before, found = dates.days(month) - number + 1, f"{month}-{number - 1:02}", []
    for category in budget.categories(month):
        left = budget.available(category, month) - budget.spent_in(category, month, until=before)
        found.append(_line(category, amounts.show(max(left, 0) // days)))
    return found or ["No budget yet."]


def runs_out(budget: Budget, args: argparse.Namespace) -> list[str]:
    month, today = args.day[:7], int(args.day[8:])
    if not budget.categories(month):
        return ["No budget yet."]
    found = []
    for category in budget.categories(month):
        available = budget.available(category, month)
        so_far = [budget.spent_in(category, month, until=f"{month}-{number:02}") for number in range(1, today + 1)]
        coming = range(today + 1, dates.days(month) + 1)
        if so_far[-1] > available:
            first = next(number for number, spent in enumerate(so_far, 1) if spent > available)
            found.append(f"{category} ran out on {month}-{first:02}")
        elif first := next((number for number in coming if so_far[-1] * number > available * today), None):
            found.append(f"{category} runs out on {month}-{first:02}")
    return found or ["Nothing runs out."]


def year(budget: Budget, args: argparse.Namespace) -> list[str]:
    months, found = [f"{args.year:04}-{number:02}" for number in range(1, 13)], []
    for category in budget.categories(months[-1]):
        counted = [month for month in months if category in budget.categories(month)]
        budgeted = sum(budget.setting(category, month)["cents"] for month in counted)
        spent = {month: budget.spent_in(category, month) for month in counted}
        most = max(counted, key=spent.get)  # the first of those that are equal
        columns = map(amounts.show, (budgeted, sum(spent.values()), budgeted - sum(spent.values())))
        found.append(f"{_line(category, *columns)}  {most if spent[most] > 0 else '-'}")
    return [f"{_line('category', 'budget', 'spent', 'difference')}  most in", *found] if found else ["No budget yet."]


def suggest(budget: Budget, month: str, count: int) -> list[str]:
    if not 1 <= count <= 24:
        raise ValueError("The number of months is from 1 to 24")
    months, found = [dates.later(month, -number) for number in range(1, count + 1)], []
    for category in sorted({category for _, category, _ in budget.spent}):
        spent = sorted(budget.spent_in(category, month) for month in months)
        twice = spent[count // 2] + spent[(count - 1) // 2]
        if twice > 0:
            found.append(_line(category, amounts.show(-(-twice // 1000) * 500)))
    return found or ["Nothing to suggest."]


SHOWN = {"month": month, "day": day, "runs-out": runs_out, "year": year}
