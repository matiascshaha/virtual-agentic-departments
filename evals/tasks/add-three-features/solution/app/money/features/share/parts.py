"""How a cost is divided."""

import re
from fractions import Fraction


def percent(text: str) -> Fraction:
    if not re.fullmatch(r"[0-9]+(\.[0-9]{1,2})?", text) or not Fraction(text):
        raise ValueError(f"{text!r} is not a percentage above zero, with at most two decimals")
    return Fraction(text)


def divide(cents: int, weights: dict[str, Fraction | int]) -> dict[str, int]:
    """Whole cents for everybody. Those from whom the most was cut off get the cents that are left, one each."""
    total = sum(weights.values())
    exact = {name: Fraction(cents) * weight / total for name, weight in weights.items()}
    parts = {name: int(part) for name, part in exact.items()}
    by_cut = sorted(exact, key=lambda name: (parts[name] - exact[name], name))
    for name in by_cut[: cents - sum(parts.values())]:
        parts[name] += 1
    return parts
