import xml.etree.ElementTree as ElementTree
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from . import BadFile


def read(raw: bytes) -> list[dict]:
    try:
        statement = ElementTree.fromstring(raw)
    except ElementTree.ParseError as problem:
        raise BadFile(f"it is not XML: {problem}") from problem
    if statement.tag != "statement":
        raise BadFile("the outer element is not <statement>")
    booked = [entry for entry in statement.findall("entry") if entry.get("status") == "BOOK"]
    return [item for entry in sorted(booked, key=_time) for item in _items(entry)]


def _time(entry: ElementTree.Element) -> datetime:
    return datetime.fromisoformat(entry.get("booked", "")).astimezone(UTC)


def _items(entry: ElementTree.Element) -> list[dict]:
    sign = 1 if entry.findtext("direction") == "credit" else -1
    if entry.findtext("reversal") == "true":
        sign = -sign
    rate = Decimal(entry.findtext("rate") or 1)
    parts = entry.findall("batch/part") or [entry]
    return [{"date": _time(entry).date().isoformat(), "text": _text(part), "cents": sign * _cents(part, rate)} for part in parts]


def _text(part: ElementTree.Element) -> str:
    return " - ".join(text for name in ("payee", "note") if (text := (part.findtext(name) or "").strip()))


def _cents(part: ElementTree.Element, rate: Decimal) -> int:
    return int((Decimal(part.findtext("amount") or 0) * rate * 100).quantize(Decimal(1), ROUND_HALF_UP))
