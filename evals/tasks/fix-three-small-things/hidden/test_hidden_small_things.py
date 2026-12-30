import pytest
from app_cli import output

FILE = "date,text,amount\n2026-04-01,Salary,100.00\n2026-05-02,TAXI to the station,-18.00\n2026-05-03,Cinema,-20.00\n"


@pytest.fixture(autouse=True)
def own_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MONEY_FILE", str(tmp_path / "money.json"))


def test_no_entries_yet():
    assert output("list", app="money") == "Nothing yet. Add a bank's file with import.\n"


def test_with_entries(tmp_path):
    (tmp_path / "file.csv").write_text(FILE)
    output("import", "northbank", str(tmp_path / "file.csv"), app="money")
    assert len(output("list", app="money").splitlines()) == 3
    assert output("month", "2026-03", app="money") == "March 2026\nNothing in this month.\n"
    assert output("month", "2026-04", app="money") == "April 2026\nIn: 100.00\nOut: 0.00\n"
    may = "May 2026\nIn: 0.00\nOut: 38.00\n  Other: 20.00\n  Transport: 18.00\nLargest: Cinema, 20.00\n"
    assert output("month", "2026-05", app="money") == may
