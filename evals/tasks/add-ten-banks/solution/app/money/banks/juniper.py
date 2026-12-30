import re
from datetime import datetime
from html.parser import HTMLParser

from . import BadFile


def read(raw: bytes) -> list[dict]:
    page = _Movements()
    page.feed(raw.decode("utf-8", "replace"))
    page.close()
    if not page.found:
        raise BadFile("there is no table movements in it")
    rows = [[" ".join(cell.split()) for cell in row["cells"]] for row in page.rows if len(row["cells"]) == 4 and not row["left_out"]]
    return [_entry(*row[:3]) for row in rows if row[3] == "EUR"][::-1]


class _Movements(HTMLParser):
    """The cells of the table `movements`, without the tables in them."""

    def __init__(self) -> None:
        super().__init__()
        self.found = False
        self.depth = 0  # 1 in the table itself, more in the tables in its cells
        self.in_cell = False
        self.rows: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "table":
            if self.depth or given.get("id") == "movements":
                self.depth += 1
                self.found = True
        elif self.depth != 1:
            return
        elif tag == "tr":
            self.rows.append({"cells": [], "left_out": "reversed" in (given.get("class") or "").split()})
            self.in_cell = False
        elif tag == "td" and self.rows:
            self.rows[-1]["cells"].append("")
            self.in_cell = True
        elif tag == "th" and self.rows:
            self.rows[-1]["left_out"] = True
            self.in_cell = False
        elif tag == "br" and self.in_cell:
            self.rows[-1]["cells"][-1] += " "

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self.depth:
            self.depth -= 1
        elif tag in ("td", "tr") and self.depth == 1:
            self.in_cell = False

    def handle_data(self, data: str) -> None:
        if self.depth == 1 and self.in_cell:
            self.rows[-1]["cells"][-1] += data


def _entry(day: str, text: str, amount: str) -> dict:
    number, _, side = amount.rpartition(" ")
    cents = int(re.sub(r"\D", "", number))
    number_day, month, year = day.split()
    date = datetime.strptime(f"{number_day} {month[:3]} {year}", "%d %b %Y").date().isoformat()
    return {"date": date, "text": text, "cents": cents if side == "CR" else -cents}
