"""The months of a loan, worked out from what was agreed."""

import math
import re
from dataclasses import dataclass
from fractions import Fraction

from ... import dates


@dataclass
class Row:
    month: str
    payment: int
    interest: int
    extra: int
    owed: int  # at the end of the month


def rate(text: str) -> str:
    """A yearly rate in percent, without zeros at its end."""
    if not re.fullmatch(r"[0-9]+(\.[0-9]{1,3})?", text) or Fraction(text) > 100:
        raise ValueError(f"{text!r} is not a rate from 0 to 100, with at most three decimals")
    whole, _, decimals = text.partition(".")
    return f"{int(whole)}.{decimals}".rstrip("0").rstrip(".")


def paused(loan: dict) -> set[str]:
    return {dates.later(pause["month"], i) for pause in loan["pauses"] for i in range(pause["count"])}


def planned_end(loan: dict) -> str:
    return dates.later(loan["start"], loan["months"] - 1 + sum(pause["count"] for pause in loan["pauses"]))


def rows(loan: dict, more: int = 0) -> list[Row]:
    """Every month until nothing is owed. `more` is paid on top in each month that is not paused."""
    owed, month, pauses, end = loan["owed"], loan["start"], paused(loan), dates.later(loan["start"], loan["months"] - 1)
    begins = {pause["month"]: pause["count"] for pause in loan["pauses"]}
    monthly, payment, stale, found = _monthly(loan["rate"]), 0, True, []
    while owed:
        if month in loan["rates"]:
            monthly, stale = _monthly(loan["rates"][month]), True
        if month in pauses:
            stale, end = True, dates.later(end, begins.get(month, 0))
        elif stale:
            payment, stale = _payment(owed, monthly, dates.between(month, end) + 1), False
        interest = math.floor(owed * monthly + Fraction(1, 2))
        owed += interest
        paid = 0 if month in pauses else owed if month == end else min(payment, owed)
        owed -= paid
        extras = [extra for extra in loan["extras"] if extra["month"] == month]
        extra = min(owed, sum(extra["cents"] for extra in extras) + (0 if month in pauses else more))
        owed -= extra
        stale = stale or any(extra["lower"] for extra in extras)
        found.append(Row(month, paid, interest, extra, owed))
        month = dates.later(month, 1)
    return found


def _monthly(rate: str) -> Fraction:
    return Fraction(rate) / 1200


def _payment(owed: int, monthly: Fraction, months: int) -> int:
    if not monthly:
        return math.ceil(Fraction(owed, months))
    grown = (1 + monthly) ** months
    return math.ceil(owed * monthly * grown / (grown - 1))
