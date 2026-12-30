from .. import amounts, month as months


def lines(entries: list[dict], month: str) -> list[str]:
    """What came in and what went out."""
    cents = [entry["cents"] for entry in months.of(entries, month)]
    came_in, went_out = sum(c for c in cents if c > 0), -sum(c for c in cents if c < 0)
    return [f"In: {amounts.show(came_in)}", f"Out: {amounts.show(went_out)}"]
