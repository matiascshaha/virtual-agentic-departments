"""What loans cost, month by month (docs/features/loan.md)."""

import argparse

from ... import amounts, dates
from .. import Refused, load, save
from . import plan


def add_to(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="action", required=True)

    def command(name: str, *arguments: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name)
        for argument in arguments:
            added.add_argument(argument, type={"months": int, "count": int, "year": int}.get(argument, str))
        return added

    command("add", "name", "amount", "rate", "months", "start")
    command("rate", "name", "month", "rate")
    command("extra", "name", "month", "amount").add_argument("--lower", action="store_true")
    command("pause", "name", "month", "count")
    command("remove", "name")
    command("list")
    command("show", "name")
    command("year", "name", "year")
    command("payoff", "name", "month")
    command("compare", "name", "amount")


def run(args: argparse.Namespace) -> list[str]:
    loans = load("loan", {})
    try:
        if args.action == "list":
            return [_title(name, loans[name]) for name in sorted(loans)] or ["No loans."]
        if args.action == "add":
            _add(loans, args)
        elif args.name not in loans:
            raise Refused(f"There is no loan {args.name}")
        elif args.action in SHOWN:
            return SHOWN[args.action](args.name, loans[args.name], args)
        elif args.action == "remove":
            del loans[args.name]
        else:
            CHANGES[args.action](loans[args.name], args)
    except ValueError as problem:
        raise Refused(str(problem)) from problem
    save("loan", loans)
    return []


def _add(loans: dict, args: argparse.Namespace) -> None:
    if args.name in loans:
        raise Refused(f"There is a loan {args.name} already")
    if not 1 <= args.months <= 600:
        raise Refused("A loan has 1 to 600 months")
    loans[args.name] = {
        "owed": _amount(args.amount),
        "rate": plan.rate(args.rate),
        "months": args.months,
        "start": dates.month(args.start),
        "rates": {},
        "extras": [],
        "pauses": [],
    }


def _new_rate(loan: dict, args: argparse.Namespace) -> None:
    loan["rates"][_planned(loan, args.month)] = plan.rate(args.rate)


def _extra(loan: dict, args: argparse.Namespace) -> None:
    loan["extras"].append({"month": _planned(loan, args.month), "cents": _amount(args.amount), "lower": args.lower})


def _pause(loan: dict, args: argparse.Namespace) -> None:
    first = _planned(loan, args.month)
    if not 1 <= args.count <= 24:
        raise Refused("A pause has 1 to 24 months")
    if first == plan.planned_end(loan):
        raise Refused(f"{first} is the last month of the loan")
    if any(dates.later(first, i) in plan.paused(loan) for i in range(args.count)):
        raise Refused("There is a pause in these months already")
    loan["pauses"].append({"month": first, "count": args.count})


def _amount(text: str) -> int:
    if (cents := amounts.read(text)) == 0:
        raise Refused("The amount cannot be zero")
    return cents


def _planned(loan: dict, month: str) -> str:
    if dates.month(month) not in {row.month for row in plan.rows(loan)}:
        raise Refused(f"{month} is not in the plan of the loan")
    return month


def _title(name: str, loan: dict) -> str:
    return f"{name}: {amounts.show(loan['owed'])} at {loan['rate']}%, last payment {plan.rows(loan)[-1].month}"


def _show(name: str, loan: dict, args: argparse.Namespace) -> list[str]:
    rows = plan.rows(loan)
    return [
        _title(name, loan),
        f"{'month':<7}{'payment':>12}{'interest':>12}{'extra':>12}{'owed':>12}",
        *(row.month + "".join(f"{amounts.show(cents):>12}" for cents in (row.payment, row.interest, row.extra, row.owed)) for row in rows),
        *_sums(rows),
    ]


def _sums(rows: list[plan.Row]) -> list[str]:
    paid, interest = sum(row.payment + row.extra for row in rows), sum(row.interest for row in rows)
    return [f"Paid: {amounts.show(paid)}", f"Interest: {amounts.show(interest)}"]


def _year(name: str, loan: dict, args: argparse.Namespace) -> list[str]:
    rows = [row for row in plan.rows(loan) if int(row.month[:4]) == args.year]
    if not rows:
        raise Refused(f"No month of the loan is in {args.year}")
    off = sum(row.payment + row.extra - row.interest for row in rows)
    return [*_sums(rows), f"Off the loan: {amounts.show(off)}", f"Owed: {amounts.show(rows[-1].owed)}"]


def _payoff(name: str, loan: dict, args: argparse.Namespace) -> list[str]:
    _planned(loan, args.month)
    rows = plan.rows(loan)
    row = next(row for row in rows if row.month == args.month)
    saved = sum(later.interest for later in rows if later.month > args.month)
    return [f"Pay {amounts.show(row.payment + row.extra + row.owed)} in {args.month}", f"Interest saved: {amounts.show(saved)}"]


def _compare(name: str, loan: dict, args: argparse.Namespace) -> list[str]:
    now, then = plan.rows(loan), plan.rows(loan, more=_amount(args.amount))
    interest = [amounts.show(sum(row.interest for row in rows)) for rows in (then, now)]
    return [f"Last payment: {then[-1].month} instead of {now[-1].month}", f"Interest: {interest[0]} instead of {interest[1]}"]


SHOWN = {"show": _show, "year": _year, "payoff": _payoff, "compare": _compare}
CHANGES = {"rate": _new_rate, "extra": _extra, "pause": _pause}
