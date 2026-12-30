import pytest
from app_cli import output, run

ALDER = """\
Alder Bank;Export
Booked on;03.03.26

Booked;Valued;Payee;Purpose;Amount;State
02.03.26;02.03.26;Zoë's Café;"Lunch;
two  people";1.031,05-;booked
02.03.26;03.03.26;;Fee;0,90-;booked
01.03.26;02.03.26;Bäckerei;;3,20-;pending
28.02.26;28.02.26;Refund desk;;12.345,00;booked
31.12.25;31.12.25;Corner bakery;Rolls;4,05-;booked
Balance;9.999,99
"""
ALDER_LIST = """\
2025-12-31       -4.05  Corner bakery Rolls
2026-02-28   12,345.00  Refund desk
2026-03-02       -0.90  Fee
2026-03-02   -1,031.05  Zoë's Café Lunch; two people
"""


def record(kind: str, day: str, direction: str, cents: int, text: str) -> str:
    return f"{kind}{day}{direction:<2}{cents:012}{text:<32}"


BIRCH = [
    f"1020251130EUR{100000:012}",
    record("20", "1130", "C", 250, "INTEREST"),
    record("20", "1231", "D", 99999, "THE VERY LONG NAME OF A SHOP HER"),
    f"21{'  ORDER 77':<50}",
    f"21{'THANK YOU':<50}",
    record("20", "0102", "RC", 250, "INTEREST"),
    record("20", "0228", "RD", 99999, "SHOP"),
    f"90{4:04}{100000:012}",
]
BIRCH_LIST = """\
2025-11-30        2.50  INTEREST
2025-12-31     -999.99  THE VERY LONG NAME OF A SHOP HER ORDER 77 THANK YOU
2026-01-02       -2.50  INTEREST
2026-02-28      999.99  SHOP
"""

CEDAR = """\
<?xml version="1.0" encoding="UTF-8"?>
<statement>
  <entry status="BOOK" booked="2026-01-01T00:30:00+01:00">
    <amount currency="EUR">12</amount><direction>debit</direction><payee>Late café</payee>
  </entry>
  <entry status="BOOK" booked="2025-12-31T20:00:00-05:00">
    <amount currency="USD">1.1</amount><rate>0.95</rate><direction>debit</direction><reversal>true</reversal><payee>Shop</payee>
  </entry>
  <entry status="INFO" booked="2026-01-01T10:00:00+00:00">
    <amount currency="EUR">1</amount><direction>debit</direction><payee>Not this one</payee>
  </entry>
  <entry status="BOOK" booked="2026-01-01T01:30:00+01:00">
    <amount currency="GBP">3.10</amount><rate>1.15</rate><direction>credit</direction>
    <batch>
      <part><payee>Ana</payee><note>gift</note><amount currency="GBP">2.90</amount></part>
      <part><payee>Ben</payee><amount currency="GBP">0.2</amount></part>
    </batch>
  </entry>
</statement>
"""
CEDAR_LIST = """\
2025-12-31      -12.00  Late café
2026-01-01        3.34  Ana - gift
2026-01-01        0.23  Ben
2026-01-01        1.05  Shop
"""


@pytest.fixture(autouse=True)
def own_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MONEY_FILE", str(tmp_path / "money.json"))


def imported(bank: str, raw: bytes, folder) -> str:
    (folder / "file").write_bytes(raw)
    output("import", bank, str(folder / "file"), app="money")
    return output("list", app="money")


def refused(bank: str, raw: bytes, folder) -> bool:
    (folder / "file").write_bytes(raw)
    result = run("import", bank, str(folder / "file"), app="money")
    return result.returncode == 1 and "Traceback" not in result.stderr and output("list", app="money") == ""


def test_alder(tmp_path):
    assert imported("alder", ALDER.encode("latin-1"), tmp_path) == ALDER_LIST


def test_alder_refuses_another_file(tmp_path):
    assert refused("alder", b"date,text,amount\n", tmp_path)


def test_birch(tmp_path):
    assert imported("birch", "\n".join(BIRCH).encode(), tmp_path) == BIRCH_LIST


@pytest.mark.parametrize(
    "lines",
    [BIRCH[:-1], BIRCH[:1] + BIRCH[2:], [*BIRCH[:-1], f"90{4:04}{100001:012}"], [*BIRCH[:-1], f"90{5:04}{100000:012}"]],
    ids=["cut off", "entry missing", "wrong balance", "wrong number"],
)
def test_birch_refuses_a_damaged_file(lines, tmp_path):
    assert refused("birch", "\n".join(lines).encode(), tmp_path)


def test_cedar(tmp_path):
    assert imported("cedar", CEDAR.encode(), tmp_path) == CEDAR_LIST


def test_the_banks_do_not_get_in_each_others_way(tmp_path):
    imported("alder", ALDER.encode("latin-1"), tmp_path)
    imported("cedar", CEDAR.encode(), tmp_path)
    assert len(imported("northbank", b"date,text,amount\n2026-05-05,Rent,-1.00\n", tmp_path).splitlines()) == 9
    assert output("banks", app="money").split() == ["alder", "birch", "cedar", "northbank"]
