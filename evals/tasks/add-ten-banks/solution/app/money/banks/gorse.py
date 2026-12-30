import json
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from . import BadFile


def read(raw: bytes) -> list[dict]:
    try:
        content = json.loads(raw)
    except ValueError as problem:
        raise BadFile(f"it is not JSON: {problem}") from problem
    if not isinstance(content, dict) or content.get("bank") != "gorse":
        raise BadFile("its bank is not gorse")
    own = {account["id"] for account in content["accounts"]}
    found = [
        transaction
        for account in content["accounts"]
        for transaction in account["transactions"]
        if transaction["state"] == "settled" and transaction.get("transfer") not in own
    ]
    return [entry for transaction in sorted(found, key=lambda transaction: transaction["at"]) for entry in _entries(transaction)]


def _entries(transaction: dict) -> list[dict]:
    day = datetime.fromtimestamp(transaction["at"] / 1000, UTC).date().isoformat()
    title, digits = " ".join(transaction["title"].split()), transaction.get("digits", 2)
    entries = [{"date": day, "text": title, "cents": _cents(transaction["minor"], digits)}]
    if roundup := transaction.get("roundup"):
        entries.append({"date": day, "text": f"Round-up: {title}", "cents": -abs(_cents(roundup, digits))})
    return entries


def _cents(minor: int, digits: int) -> int:
    return int((Decimal(minor) * 100 / 10**digits).quantize(Decimal(1), ROUND_HALF_UP))
