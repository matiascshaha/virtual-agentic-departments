import csv
from pathlib import Path

from .catalog import UnknownProduct, find


class WrongLines(Exception):
    pass


def read_order(path: Path) -> list[str]:
    skus, problems = [], []
    with path.open(newline="") as file:
        rows = csv.DictReader(file)
        for row in rows:
            try:
                skus += [find(row["product"]).sku] * whole_number(row["quantity"])
            except UnknownProduct as error:
                problems.append(f"line {rows.line_num}: unknown product {error}")
            except ValueError as error:
                problems.append(f"line {rows.line_num}: {error}")
    if problems:
        raise WrongLines("\n".join(problems))
    return skus


def whole_number(text: str | None) -> int:
    if not text or not text.strip().isdecimal() or int(text) < 1:
        raise ValueError(f"{text!r} is not a whole number of 1 or more")
    return int(text)
