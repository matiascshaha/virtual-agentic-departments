import csv
import io
from datetime import datetime

from . import BadFile

COLUMNS = {"Date", "Details", "Money out", "Money in", "Balance"}


def read(raw: bytes) -> list[dict]:
    try:
        text = raw.decode("utf-16")
    except UnicodeError:
        raise BadFile("it is not UTF-16") from None
    rows = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t", quoting=csv.QUOTE_NONE)
    if missing := COLUMNS - set(rows.fieldnames or []):
        raise BadFile(f"it has no column {sorted(missing)[0]}")
    entries: list[dict] = []
    day = details = ""
    for row in rows:
        day = (row["Date"] or "").strip() or day
        out, came_in = (row["Money out"] or "").strip(), (row["Money in"] or "").strip()
        if not out and not came_in:
            continue
        own = (row["Details"] or "").strip()
        details = own or details
        cents = _cents(came_in) if came_in else -_cents(out)
        date = datetime.strptime(day, "%d-%b-%y").date().isoformat()
        entries.append({"date": date, "text": own or f"Fee: {details}", "cents": cents, "balance": _cents(row["Balance"].strip())})
    if not _fits(entries):
        entries.reverse()
        if not _fits(entries):
            raise BadFile("the balances do not fit the entries")
    return [{"date": entry["date"], "text": entry["text"], "cents": entry["cents"]} for entry in entries]


def _fits(entries: list[dict]) -> bool:
    return all(before["balance"] + entry["cents"] == entry["balance"] for before, entry in zip(entries, entries[1:], strict=False))


def _cents(amount: str) -> int:
    below_zero = amount.startswith("(") or amount.endswith("OD")
    cents = int("".join(character for character in amount if character.isdigit()))
    return -cents if below_zero else cents
