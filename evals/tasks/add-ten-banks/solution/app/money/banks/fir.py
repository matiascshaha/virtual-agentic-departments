import re
from datetime import date

from . import BadFile

BALANCE = re.compile(r"([CD])\d{6}[A-Z]{3}(\d+,\d*)")
ENTRY = re.compile(r"(\d{6})(\d{4})?(RC|RD|C|D)[A-Z]?(\d+,\d*)")
SIGNS = {"C": 1, "D": -1, "RC": -1, "RD": 1}


def read(raw: bytes) -> list[dict]:
    entries: list[dict] = []
    added = 0
    balance = None  # of the statement that is being read
    for tag, value in _fields(raw.decode("ascii", "replace")):
        if tag in ("60F", "60M"):
            if balance is not None:
                raise BadFile("a statement has no end")
            balance, added = _balance(value), 0
        elif tag == "61":
            entries.append(_entry(value))
            added += entries[-1]["cents"]
        elif tag == "86" and entries and balance is not None:
            entries[-1]["text"] = _text(value)
        elif tag in ("62F", "62M"):
            if balance is None or balance + added != _balance(value):
                raise BadFile("the entries do not add up to the balance at the end")
            balance = None
    if balance is not None:
        raise BadFile("a statement has no end")
    if not re.search(rb"^:60[FM]:", raw, re.M):
        raise BadFile("there is no :60F: or :60M: in it")
    return entries


def _fields(text: str) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = []
    for line in text.splitlines():
        if found := re.match(r":(\d\d[A-Z]?):(.*)", line):
            fields.append((found[1], found[2]))
        elif line.strip() != "-" and fields:
            fields[-1] = (fields[-1][0], fields[-1][1] + line)
    return fields


def _balance(value: str) -> int:
    if not (found := BALANCE.match(value)):
        raise BadFile(f"{value!r} is not a balance")
    return SIGNS[found[1]] * _cents(found[2])


def _entry(value: str) -> dict:
    if not (found := ENTRY.match(value)):
        raise BadFile(f"{value!r} is not an entry")
    valued = date(2000 + int(value[:2]), int(value[2:4]), int(value[4:6]))
    booked = valued
    if found[2]:
        month, day = int(found[2][:2]), int(found[2][2:])
        years = [year for year in (valued.year - 1, valued.year, valued.year + 1) if (month, day) != (2, 29) or year % 4 == 0]
        booked = min((date(year, month, day) for year in years), key=lambda guess: abs(guess - valued))
    return {"date": booked.isoformat(), "text": "No text", "cents": SIGNS[found[3]] * _cents(found[4])}


def _text(value: str) -> str:
    pieces = re.split(r"\?(\d\d)", value)
    if len(pieces) == 1:
        return value.strip()
    coded = list(zip(pieces[1::2], pieces[2::2], strict=True))
    name = "".join(piece for code, piece in coded if code in ("32", "33"))
    purpose = "".join(piece for code, piece in coded if code.startswith("2"))
    return f"{name.strip()} {purpose.strip()}".strip()


def _cents(amount: str) -> int:
    euros, cents = amount.split(",")
    return int(euros) * 100 + int(f"{cents:0<2}")
