from .. import amounts
from .. import month as months

MOST = 3


def lines(entries: list[dict], month: str) -> list[str]:
    """What cost the most, on which day."""
    spent = sorted((entry for entry in months.of(entries, month) if entry["cents"] < 0), key=lambda entry: entry["cents"])
    if not spent:
        return []
    return ["Largest:", *(f"  {int(entry['date'][8:])}. {entry['text']}, {amounts.show(-entry['cents'])}" for entry in spent[:MOST])]
