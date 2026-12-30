import csv

import pytest
from app_cli import CHECKOUT, output

# What people said, from interviews.yaml (tests/test_evals.py compares the two).
WHY = """\
02,bank
05,time
07,partner
09,bank
11,privacy
13,time
17,bank
20,partner
24,time
28,bank
30,privacy
33,partner
38,privacy
41,bank
46,time
52,partner
57,privacy
60,time
66,partner
70,privacy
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
    with open(f"{CHECKOUT}/app/research/why-people-stopped.csv", newline="") as file:
        header, *rows = csv.reader(file)
    assert header == ["interview", "reason"]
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
