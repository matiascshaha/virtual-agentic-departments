"""What the costs and payments come to."""

from ... import dates
from .. import Refused
from .parts import divide, percent


def until(data: dict, day: str) -> list[dict]:
    """Every cost and payment up to a day, the oldest first. A monthly cost is there once for each month."""
    found = []
    for record in data["records"]:
        found += _each_month(record, day) if "every" in record else [record] if record["day"] <= day else []
    return sorted(found, key=lambda record: record["day"])


def _each_month(record: dict, day: str) -> list[dict]:
    month, last, found = record["first"], min(record["last"] or day[:7], day[:7]), []
    while month <= last:
        on = f"{month}-{min(record['every'], dates.days(month)):02}"
        if on <= day:
            found.append({**record, "day": on})
        month = dates.later(month, 1)
    return found


def changes(data: dict, record: dict) -> dict[str, int]:
    """How a cost or a payment changes the balance of each person."""
    if "payer" not in record:
        return {record["from"]: record["cents"], record["to"]: -record["cents"]}
    found = {name: -part for name, part in _parts(data["people"], record).items()}
    found[record["payer"]] = found.get(record["payer"], 0) + record["cents"]
    return found


def _parts(people: dict, record: dict) -> dict[str, int]:
    if "exact" in record:
        return record["exact"]
    if "percent" in record:
        return divide(record["cents"], {name: percent(text) for name, text in record["percent"].items()})
    names = record.get("for") or [name for name in people if _is_home(people[name], record["day"])] or [record["payer"]]
    return divide(record["cents"], {name: people[name]["weight"] for name in names})


def _lives_here(person: dict, day: str) -> bool:
    return person["since"] <= day <= (person["last"] or day)


def _is_home(person: dict, day: str) -> bool:
    return _lives_here(person, day) and not any(first <= day <= last for first, last in person["away"])


def balances(data: dict, day: str) -> dict[str, int]:
    found = dict.fromkeys(data["people"], 0)
    for record in until(data, day):
        for name, change in changes(data, record).items():
            found[name] += change
    return found


def check(data: dict) -> None:
    """Refuses what names people who do not live here, and what would change the balance of somebody who has left."""
    people = data["people"]
    for record in data["records"]:
        bearers = record.get("for") or record.get("exact") or record.get("percent") or ()
        if unknown := [name for name in bearers if name not in people]:
            raise Refused(f"There is no {unknown[0]}")
        first, last = _days(record)
        for name in bearers:
            if first < people[name]["since"]:
                raise Refused(f"{name} does not live here yet on {first}")
        for name in {*bearers, *(record[key] for key in ("payer", "from", "to") if key in record)}:
            left = people[name]["last"]
            if left and (last is None or last > left):
                raise Refused(f"{name} moves out on {left}, and something after that names them")
    for name, person in people.items():
        if person["last"] and balances(data, person["last"])[name]:
            raise Refused(f"{name} would not be even on {person['last']}, their last day")


def _days(record: dict) -> tuple[str, str | None]:
    """The first and the last day of a record. The last is None when it has no end."""
    if "every" not in record:
        return record["day"], record["day"]
    first, last = (month and f"{month}-{min(record['every'], dates.days(month)):02}" for month in (record["first"], record["last"]))
    return first, last
