from . import BadFile

SIGNS = {"C": 1, "D": -1, "RC": -1, "RD": 1}


def read(raw: bytes) -> list[dict]:
    records = [(line[:2], line[2:]) for line in raw.decode("ascii", "replace").splitlines() if line.strip()]
    if not records or records[0][0] != "10":
        raise BadFile("it does not begin with a start record")
    if records[-1][0] != "90":
        raise BadFile("the end record is missing")
    first = records[0][1]
    entries: list[dict] = []
    for kind, record in records[1:-1]:
        if kind == "20":
            entries.append(_entry(record, first))
        elif kind == "21":
            entries[-1]["text"] = f"{entries[-1]['text']} {record.strip()}".strip()
    return entries


def _entry(record: str, first: str) -> dict:
    year, month = int(first[:4]), record[:2]
    if month < first[4:6]:
        year += 1
    return {
        "date": f"{year}-{month}-{record[2:4]}",
        "text": record[18:50].strip(),
        "cents": SIGNS[record[4:6].strip()] * int(record[6:18]),
    }
