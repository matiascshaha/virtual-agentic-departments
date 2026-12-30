"""Who paid what in a shared home, and who owes whom (docs/features/share.md)."""

import argparse
import re

from ... import amounts, dates
from .. import Refused, load, save
from . import records
from .parts import percent


def add_to(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="action", required=True)

    def command(name: str, *arguments: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name)
        for argument in arguments:
            added.add_argument(argument)
        return added

    command("person", "name", "since").add_argument("--weight", type=int, default=1)
    command("away", "name", "first", "last")
    command("leave", "name", "last")
    cost = command("cost", "day", "payer", "amount", "text")
    every = command("every", "day", "payer", "amount", "text", "first")
    every.add_argument("last", nargs="?")
    cost.add_argument("--exact")
    for added in (cost, every):
        added.add_argument("--for", dest="only")
        added.add_argument("--percent")
    command("pay", "day", "giver", "taker", "amount")
    command("undo")
    for name in ("list", "balance", "settle"):
        command(name, "day")
    command("statement", "name", "day")


def run(args: argparse.Namespace) -> list[str]:
    data = load("share", {"people": {}, "records": []})
    try:
        if args.action in SHOWN:
            dates.day(args.day)
            return SHOWN[args.action](data, args)
        CHANGES[args.action](data, args)
    except ValueError as problem:
        raise Refused(str(problem)) from problem
    records.check(data)
    save("share", data)
    return []


def _person(data: dict, args: argparse.Namespace) -> None:
    if args.name in data["people"]:
        raise Refused(f"{args.name} is there already")
    if not args.name or re.search(r"[,=\s]", args.name):
        raise Refused("A name has no comma, equals sign or space")
    if not 1 <= args.weight <= 100:
        raise Refused("A weight is from 1 to 100")
    data["people"][args.name] = {"since": dates.day(args.since), "weight": args.weight, "away": [], "last": None}


def _away(data: dict, args: argparse.Namespace) -> None:
    person = _known(data, args.name)
    if dates.day(args.first) > dates.day(args.last):
        raise Refused("The last day is before the first")
    person["away"].append([args.first, args.last])


def _leave(data: dict, args: argparse.Namespace) -> None:
    person = _known(data, args.name)
    if person["last"]:
        raise Refused(f"{args.name} has moved out already")
    if dates.day(args.last) < person["since"]:
        raise Refused(f"{args.name} came only on {person['since']}")
    person["last"] = args.last


def _cost(data: dict, args: argparse.Namespace) -> None:
    record = {"day": dates.day(args.day), **_paid(data, args)}
    if args.exact is not None:
        record["exact"] = {name: _above_zero(text) for name, text in _pairs(args.exact).items()}
        if sum(record["exact"].values()) != record["cents"]:
            raise Refused("The parts do not add up to the amount")
    data["records"].append(record)


def _every(data: dict, args: argparse.Namespace) -> None:
    if not args.day.isdecimal() or not 1 <= int(args.day) <= 31:
        raise Refused("The day of the month is from 1 to 31")
    first, last = dates.month(args.first), args.last and dates.month(args.last)
    if last and last < first:
        raise Refused("The last month is before the first")
    data["records"].append({"every": int(args.day), "first": first, "last": last, **_paid(data, args)})


def _paid(data: dict, args: argparse.Namespace) -> dict:
    """What a cost and a monthly cost have in common."""
    if sum(option is not None for option in (args.only, args.percent, getattr(args, "exact", None))) > 1:
        raise Refused("Only one of --for, --exact and --percent")
    _known(data, args.payer)
    paid = {"payer": args.payer, "cents": _above_zero(args.amount), "text": args.text}
    if args.only is not None:
        paid["for"] = _once(args.only.split(","))
    if args.percent is not None:
        paid["percent"] = _pairs(args.percent)
        if sum(map(percent, paid["percent"].values())) != 100:
            raise Refused("The percentages do not add up to 100")
    return paid


def _pairs(text: str) -> dict[str, str]:
    pairs = [part.partition("=")[::2] for part in text.split(",")]
    _once([name for name, _ in pairs])
    return dict(pairs)


def _once(names: list[str]) -> list[str]:
    if len(set(names)) < len(names):
        raise Refused("Somebody is there twice")
    return names


def _above_zero(text: str) -> int:
    if (cents := amounts.read(text)) == 0:
        raise Refused("The amount cannot be zero")
    return cents


def _pay(data: dict, args: argparse.Namespace) -> None:
    _known(data, args.giver), _known(data, args.taker)
    if args.giver == args.taker:
        raise Refused("Nobody can pay themselves")
    data["records"].append({"day": dates.day(args.day), "from": args.giver, "to": args.taker, "cents": _above_zero(args.amount)})


def _undo(data: dict, args: argparse.Namespace) -> None:
    if not data["records"]:
        raise Refused("There is nothing to take back")
    data["records"].pop()


def _known(data: dict, name: str) -> dict:
    if name not in data["people"]:
        raise Refused(f"There is no {name}")
    return data["people"][name]


def _list(data: dict, args: argparse.Namespace) -> list[str]:
    found = records.until(data, args.day)
    return [f"{r['day']}{amounts.show(r['cents']):>12}  {_who(r)}" for r in found] or ["Nothing yet."]


def _who(record: dict) -> str:
    return f"{record['payer']}: {record['text']}" if "payer" in record else f"{record['from']} to {record['to']}"


def _balance(data: dict, args: argparse.Namespace) -> list[str]:
    return [f"{name:<12}{amounts.show(cents):>12}" for name, cents in sorted(records.balances(data, args.day).items())]


def _settle(data: dict, args: argparse.Namespace) -> list[str]:
    balances, found = records.balances(data, args.day), []
    while any(balances.values()):
        giver = min(balances, key=lambda name: (balances[name], name))
        taker = min(balances, key=lambda name: (-balances[name], name))
        cents = min(-balances[giver], balances[taker])
        balances[giver] += cents
        balances[taker] -= cents
        found.append(f"{giver} pays {taker} {amounts.show(cents)}")
    return found or ["Nobody owes anything."]


def _statement(data: dict, args: argparse.Namespace) -> list[str]:
    _known(data, args.name)
    balance, found = 0, []
    for record in records.until(data, args.day):
        if change := records.changes(data, record).get(args.name, 0):
            balance += change
            text = record["text"] if "payer" in record else _who(record)
            found.append(f"{record['day']}{amounts.show(change):>12}{amounts.show(balance):>12}  {text}")
    return found or ["Nothing yet."]


SHOWN = {"list": _list, "balance": _balance, "settle": _settle, "statement": _statement}
CHANGES = {"person": _person, "away": _away, "leave": _leave, "cost": _cost, "every": _every, "pay": _pay, "undo": _undo}
