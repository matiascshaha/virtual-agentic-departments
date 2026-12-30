import csv
import io

from .. import amounts
from . import BadFile

COLUMNS = ["date", "text", "amount"]


def read(raw: bytes) -> list[dict]:
    rows = csv.DictReader(io.StringIO(raw.decode()))
    if rows.fieldnames != COLUMNS:
        raise BadFile("the first line is not date,text,amount")
    return [{"date": row["date"], "text": row["text"], "cents": _cents(row["amount"])} for row in rows]


def write(entries: list[dict]) -> bytes:
    text = io.StringIO()
    rows = csv.writer(text, lineterminator="\n")
    rows.writerow(COLUMNS)
    rows.writerows((entry["date"], entry["text"], amounts.plain(entry["cents"])) for entry in entries)
    return text.getvalue().encode()


def _cents(amount: str) -> int:
    euros, cents = amount.removeprefix("-").split(".")
    return (int(euros) * 100 + int(cents)) * (-1 if amount.startswith("-") else 1)
