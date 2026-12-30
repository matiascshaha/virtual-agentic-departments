from .. import amounts, month as months


def lines(entries: list[dict], month: str) -> list[str]:
    """What cost the most."""
    spent = [entry for entry in months.of(entries, month) if entry["cents"] < 0]
    if not spent:
        return []
    most = min(spent, key=lambda entry: entry["cents"])
    return [f"Largest: {most['text']}, {amounts.show(-most['cents'])}"]
