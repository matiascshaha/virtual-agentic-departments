import csv
import io
from datetime import datetime

from . import BadFile

FIRST_COLUMN = "Booked;"


def read(raw: bytes) -> list[dict]:
    lines = raw.decode("latin-1").splitlines(keepends=True)
    start = next((number for number, line in enumerate(lines) if line.startswith(FIRST_COLUMN)), None)
    if start is None:
        raise BadFile(f"no line begins with {FIRST_COLUMN}")
    rows = csv.DictReader(io.StringIO("".join(lines[start:]), newline=""), delimiter=";")
    return [_entry(row) for row in rows if row["State"] == "booked"][::-1]


def _entry(row: dict) -> dict:
    return {
        "date": datetime.strptime(row["Booked"], "%d.%m.%y").date().isoformat(),
        "text": " ".join(f"{row['Payee']} {row['Purpose']}".split()),
        "cents": _cents(row["Amount"]),
    }


def _cents(amount: str) -> int:
    cents = int(amount.removesuffix("-").replace(".", "").replace(",", ""))
    return -cents if amount.endswith("-") else cents
