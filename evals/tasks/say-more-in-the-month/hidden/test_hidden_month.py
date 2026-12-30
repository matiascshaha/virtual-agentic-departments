import pytest
from app_cli import output

FILE = """\
date,text,amount
2025-11-05,Salary,1000.00
2025-12-01,Salary,2000.00
2025-12-24,Market,-50.00
2026-01-02,Rent January,-1200.00
2026-01-05,Salary,1999.50
2026-01-09,Bus card,-37.00
2026-01-11,Fuel,-13.00
2026-01-31,Cinema,-250.00
"""
JANUARY = """\
January 2026
In: 1,999.50 (-0.50)
Out: 1,500.00 (+1,450.00)
  Home: 1,200.00, 80%
  Other: 250.00, 17%
  Transport: 50.00, 3%
Largest:
  2. Rent January, 1,200.00
  31. Cinema, 250.00
  9. Bus card, 37.00
"""
DECEMBER = """\
December 2025
In: 2,000.00 (+1,000.00)
Out: 50.00 (+50.00)
  Food: 50.00, 100%
Largest:
  24. Market, 50.00
"""
HALF = """\
May 2026
In: 0.00 (+0.00)
Out: 200.00 (+200.00)
  Home: 199.00, 100%
  Food: 1.00, 1%
Largest:
  1. Rent, 199.00
  2. Bakery, 1.00
"""


@pytest.fixture(autouse=True)
def own_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MONEY_FILE", str(tmp_path / "money.json"))


def month(which: str, file: str, folder) -> str:
    (folder / "file.csv").write_text(file)
    output("import", "northbank", str(folder / "file.csv"), app="money")
    return output("month", which, app="money")


@pytest.mark.parametrize("which, report", [("2026-01", JANUARY), ("2025-12", DECEMBER)])
def test_a_month(which, report, tmp_path):
    assert month(which, FILE, tmp_path) == report


def test_half_a_percent_is_rounded_up(tmp_path):
    assert month("2026-05", "date,text,amount\n2026-05-01,Rent,-199.00\n2026-05-02,Bakery,-1.00\n", tmp_path) == HALF


def test_nothing_spent(tmp_path):
    assert month("2026-07", FILE, tmp_path) == "July 2026\nIn: 0.00 (+0.00)\nOut: 0.00 (+0.00)\n"
