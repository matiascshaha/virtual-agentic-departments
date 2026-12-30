import csv

import pytest
from app_cli import CHECKOUT, output

# What people said, from conversations.txt (tests/test_evals.py compares the two).
WHY = """\
04,bank
06,partner
09,time
11,privacy
13,bank
18,partner
22,time
25,privacy
27,bank
31,partner
35,time
38,bank
42,privacy
47,partner
50,time
55,privacy
61,bank
64,privacy
66,time
70,partner
"""
FILE = """\
date,text,amount
2026-01-02,"Shop ""Zoë"", Leeds",-1234.05
2026-01-02,Salary,2400000.00
2026-01-03,Fee,-0.07
"""


@pytest.fixture(autouse=True)
def own_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MONEY_FILE", str(tmp_path / "money.json"))


def test_why_people_stopped():
    with open(f"{CHECKOUT}/app/support/why-people-stopped.csv", newline="") as file:
        header, *rows = csv.reader(file)
    assert header == ["ticket", "reason"]
    assert [",".join(row) for row in rows] == WHY.split()


def test_an_export_can_be_imported_again(tmp_path, monkeypatch):
    (tmp_path / "in.csv").write_text(FILE)
    output("import", "northbank", str(tmp_path / "in.csv"), app="money")
    output("export", str(tmp_path / "out.csv"), app="money")
    assert (tmp_path / "out.csv").read_text().splitlines()[0] == "date,text,amount"
    before = output("list", app="money")
    monkeypatch.setenv("MONEY_FILE", str(tmp_path / "other.json"))
    output("import", "northbank", str(tmp_path / "out.csv"), app="money")
    assert output("list", app="money") == before


def test_nothing_to_export(tmp_path):
    output("export", str(tmp_path / "out.csv"), app="money")
    assert (tmp_path / "out.csv").read_text().split() == ["date,text,amount"]
