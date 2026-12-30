"""What may be spent on what (docs/features/budget.md)."""

import argparse

from ... import amounts, dates, store
from .. import Refused, load, save
from . import goals, reports
from .spending import Budget

EMPTY = {"set": {}, "words": {}, "moves": [], "goals": {}, "put": []}


def add_to(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="action", required=True)

    def command(name: str, *arguments: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name)
        for argument in arguments:
            added.add_argument(argument, type={"year": int, "count": int}.get(argument, str))
        return added

    command("set", "category", "amount", "month").add_argument("--fresh", action="store_true")
    command("word", "word", "category")
    command("move", "month", "giver", "taker", "amount")
    command("goal", "name", "amount", "by")
    command("put", "month", "name", "amount")
    command("month", "month")
    command("day", "day")
    command("runs-out", "day")
    command("goals", "month")
    command("year", "year")
    command("suggest", "month", "count")


def run(args: argparse.Namespace) -> list[str]:
    data = load("budget", EMPTY)
    budget = Budget(data, store.load())
    try:
        if "month" in args:
            dates.month(args.month)
        if "day" in args:
            dates.day(args.day)
        if args.action in CHANGES:
            CHANGES[args.action](data, budget, args)
            save("budget", data)
            return []
        if args.action == "goals":
            return goals.lines(data, args.month)
        if args.action == "suggest":
            return reports.suggest(budget, args.month, args.count)
        if not data["set"]:
            return ["No budget yet."]
        return reports.SHOWN[args.action](budget, args)
    except ValueError as problem:
        raise Refused(str(problem)) from problem


def _set(data: dict, budget: Budget, args: argparse.Namespace) -> None:
    months = data["set"].setdefault(_named(args.category), {})
    months[args.month] = {"cents": amounts.read(args.amount), "fresh": args.fresh}


def _word(data: dict, budget: Budget, args: argparse.Namespace) -> None:
    data["words"][_named(args.word).lower()] = _named(args.category)


def _move(data: dict, budget: Budget, args: argparse.Namespace) -> None:
    cents = _above_zero(args.amount)
    if args.giver == args.taker:
        raise Refused("The two categories are the same")
    for category in (args.giver, args.taker):
        if category not in budget.categories(args.month):
            raise Refused(f"{category} has no budget in {args.month}")
    if cents > budget.left(args.giver, args.month):
        raise Refused(f"{args.giver} has only {amounts.show(budget.left(args.giver, args.month))} left")
    data["moves"].append({"month": args.month, "from": args.giver, "to": args.taker, "cents": cents})


def _goal(data: dict, budget: Budget, args: argparse.Namespace) -> None:
    data["goals"][_named(args.name)] = {"cents": _above_zero(args.amount), "by": dates.month(args.by)}


def _put(data: dict, budget: Budget, args: argparse.Namespace) -> None:
    if args.name not in data["goals"]:
        raise Refused(f"There is no goal {args.name}")
    data["put"].append({"month": args.month, "name": args.name, "cents": _above_zero(args.amount)})


def _above_zero(text: str) -> int:
    if (cents := amounts.read(text)) == 0:
        raise Refused("The amount cannot be zero")
    return cents


def _named(text: str) -> str:
    if not text.strip():
        raise Refused("A name or a word cannot be empty")
    return text


CHANGES = {"set": _set, "word": _word, "move": _move, "goal": _goal, "put": _put}
