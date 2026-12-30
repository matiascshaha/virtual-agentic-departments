import re
from datetime import date

from . import BadFile

DATE = re.compile(r"\s*(\d{1,2})/\s*(\d{1,2})'\s*(\d{1,2})$")


def read(raw: bytes) -> list[dict]:
    lines = [line.strip() for line in raw.decode("utf-8-sig", "replace").splitlines()]
    if not lines or lines[0] != "!Type:Bank":
        raise BadFile("the first line is not !Type:Bank")
    entries: list[dict] = []
    record: list[str] = []
    for line in lines[1:]:
        if line == "^":
            entries += _entries(record)
            record = []
        elif line:
            record.append(line)
    if record:
        raise BadFile("the last entry has no end")
    return sorted(entries, key=lambda entry: entry["date"])


def _entries(record: list[str]) -> list[dict]:
    fields: dict[str, str] = {}
    parts: list[dict[str, str]] = []
    for line in record:
        if line[0] == "S":
            parts.append({})
        elif line[0] in "E$" and parts:
            parts[-1][line[0]] = line[1:].strip()
        else:
            fields[line[0]] = line[1:].strip()
    day, total = _date(fields.get("D", "")), _cents(fields.get("T", ""))
    if total == 0:
        return []
    if not parts:
        return [{"date": day, "text": _text(fields, fields.get("M", "")), "cents": total}]
    amounts = [_cents(part.get("$", "")) for part in parts]
    if sum(amounts) != total:
        raise BadFile(f"the parts of the entry of {day} do not add up")
    return [{"date": day, "text": _text(fields, part.get("E", "")), "cents": cents} for part, cents in zip(parts, amounts, strict=True)]


def _date(text: str) -> str:
    if not (found := DATE.match(text)):
        raise BadFile(f"{text!r} is not a date such as 1/5'26")
    month, day, year = map(int, found.groups())
    return date(2000 + year, month, day).isoformat()


def _text(fields: dict[str, str], memo: str) -> str:
    check = f"Check {fields['N']}: " if fields.get("N") else ""
    return check + " ".join(part for part in (fields.get("P", ""), f"({memo})" if memo else "") if part)


def _cents(amount: str) -> int:
    try:
        return int(amount.replace(",", "").replace(".", ""))
    except ValueError:
        raise BadFile(f"{amount!r} is not an amount") from None
