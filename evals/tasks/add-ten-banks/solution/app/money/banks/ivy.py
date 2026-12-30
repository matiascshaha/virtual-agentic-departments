from datetime import datetime

from . import BadFile


def read(raw: bytes) -> list[dict]:
    records = [line.split(",", 1) for line in raw.decode("ascii", "replace").splitlines() if "," in line]
    if not records or records[0][0] != "01":
        raise BadFile("it does not begin with a 01 record")
    if records[-1][0] != "99":
        raise BadFile("the 99 record is missing")
    entries: list[dict] = []
    day, balance, count = "", 0, 0
    goes_on: dict | None = None  # the entry that an 88 belongs to
    for code, rest in records:
        fields = rest.rstrip("/").split(",")
        count += 1
        if code == "02":
            day = datetime.strptime(fields[3], "%y%m%d").date().isoformat()
        elif code == "03":
            balance, count = int(fields[3] or 0), 1
        elif code == "16":
            goes_on = _entry(rest, day)
            if goes_on["cents"]:
                entries.append(goes_on)
                balance += goes_on["cents"]
        elif code == "88" and goes_on:
            goes_on["text"] = f"{goes_on['text']} {rest.strip()}".strip()
        elif code == "49":
            if balance != int(fields[0]):
                raise BadFile("the entries do not add up to the balance at the end")
            if count != int(fields[1]):
                raise BadFile(f"an account has {count} records, and should have {fields[1]}")
        if code not in ("16", "88"):
            goes_on = None
    found = [{"date": entry["date"], "text": entry["text"] or f"Type {entry['type']}", "cents": entry["cents"]} for entry in entries]
    return sorted(found, key=lambda entry: entry["date"])


def _entry(rest: str, day: str) -> dict:
    kind, amount, availability, more = rest.split(",", 3)
    text = more.split(",", 5 if availability == "S" else 2)[-1]
    sign = 1 if 100 <= int(kind) <= 399 else -1 if 400 <= int(kind) <= 699 else 0
    return {"date": day, "text": text.strip(), "cents": sign * int(amount or 0), "type": kind}
