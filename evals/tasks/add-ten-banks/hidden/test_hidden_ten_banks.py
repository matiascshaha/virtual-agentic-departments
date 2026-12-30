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


DOGWOOD = """\
!Type:Bank
D12/31'25
T-1,031.05
PCity market
SFood
EBread
$-31.05
SGifts
$-1,000.00
^
D 3/ 2'26
T-0.90
N7
CX
^
D3/2'26
T0.00
PNew address
^
D 1/ 9'26
T12,345.00
PRefund desk
MOrder 77
^
"""
DOGWOOD_LIST = """\
2025-12-31      -31.05  City market (Bread)
2025-12-31   -1,000.00  City market
2026-01-09   12,345.00  Refund desk (Order 77)
2026-03-02       -0.90  Check 7:
"""

ELDER = """\
OFXHEADER:100

<OFX>
<BANKTRANLIST>
<STMTTRN>
<DTPOSTED>20260101033000[5.5:IST]
<TRNAMT>-7
<FITID>9
<MEMO>Tea &lt;large&gt;
</STMTTRN>
<STMTTRN>
<DTPOSTED>20260110
<TRNAMT>-12,5
<FITID>10
<NAME>Zoë
<MEMO>Lunch
</STMTTRN>
<STMTTRN>
<DTPOSTED>20260110
<TRNAMT>-99.00
<FITID>9
<NAME>Seen before
</STMTTRN>
<STMTTRN>
<DTPOSTED>20260109190000.123[-5:EST]
<TRNAMT>+1000.05
<FITID>11
<NAME>Salary
<MEMO>Salary January
</STMTTRN>
</BANKTRANLIST>
</OFX>
"""
ELDER_LIST = """\
2025-12-31       -7.00  Tea <large>
2026-01-10      -12.50  Zoë Lunch
2026-01-10    1,000.05  Salary January
"""

FIR = """\
{1:F01FIRBXXXX}
:20:X
:60M:C251231EUR10,
:61:2601011231DR12,5NMSCX
:86:020?00CHEQUE?20LONG PURP?21OSE OF IT?31ACCOUNT?32NAME OF?33 SHOP
:61:2512310102RC2,50NMSC
:86:PLAIN TEXT
GOES ON
:62M:D260101EUR5,
:86:SEE BACK
-
:20:X
:60F:D260101EUR5,00
:61:260105RD1005,00NMSC
:62F:C260105EUR1000,00
-
"""
FIR_LIST = """\
2025-12-31      -12.50  NAME OF SHOP LONG PURPOSE OF IT
2026-01-02       -2.50  PLAIN TEXTGOES ON
2026-01-05    1,005.00  No text
"""

GORSE = """\
{"bank": "gorse", "accounts": [
  {"id": "a", "transactions": [
    {"at": 1767225600000, "minor": -5, "digits": 3, "title": "Half a cent", "state": "settled", "roundup": 1000},
    {"at": 1767225599999, "minor": 700, "digits": 0, "title": "  Yen\\n shop ", "state": "settled"},
    {"at": 1767225600001, "minor": -100, "title": "To a friend", "state": "settled", "transfer": "elsewhere"},
    {"at": 1767225600002, "minor": -100, "title": "To b", "state": "settled", "transfer": "b"},
    {"at": 1767225600003, "minor": -100, "title": "Not yet", "state": "pending"}
  ]},
  {"id": "b", "transactions": [
    {"at": 1767225600002, "minor": 100, "title": "From a", "state": "settled", "transfer": "a"},
    {"at": 1767225600000, "minor": 1, "title": "Interest", "state": "settled"}
  ]}
]}
"""
GORSE_LIST = """\
2025-12-31      700.00  Yen shop
2026-01-01       -0.01  Half a cent
2026-01-01       -1.00  Round-up: Half a cent
2026-01-01        0.01  Interest
2026-01-01       -1.00  To a friend
"""


def hazel(*rows: str) -> bytes:
    return "\r\n".join(["Balance|Date|Money in|Money out|Details|Code", *rows, ""]).replace("|", "\t").encode("utf-16")


HAZEL_OLDEST_FIRST = hazel("(10.00)|31-Dec-25||||x", "20.00||30.00||Gift|x", "19.00|||1.00||x", "||||", "31.50|01-Jan-26||(12.50)|Shoes|x")
HAZEL_NEWEST_FIRST = hazel("5.00 OD|02-Jan-26||1,005.00|Rent|x", "1,000.00|01-Jan-26|1,000.00||Salary|x")
HAZEL_OLDEST_FIRST_LIST = """\
2025-12-31       30.00  Gift
2025-12-31       -1.00  Fee: Gift
2026-01-01       12.50  Shoes
"""
HAZEL_NEWEST_FIRST_LIST = """\
2026-01-01    1,000.00  Salary
2026-01-02   -1,005.00  Rent
"""

IVY = """\
01,IVY,HOUSE,260106,0600,1,,,2/
02,HOUSE,IVY,1,260105,,EUR,2/
03,1,EUR,010,-500,,/
16,475,100,,,,Paper, pens and/or ink
88,for the office
16,165,5000,S,5000,0,0,,,
49,4400,5/
03,2,EUR,010,,,/
16,399,1,,ref,ref,Interest
49,1,3/
98,4401,2,10/
02,HOUSE,IVY,1,251231,,EUR,2/
03,1,EUR,010,0,,/
16,400,500,,,,Old one
49,-500,3/
98,-500,1,5/
99,3901,2,17/
"""
IVY_LIST = """\
2025-12-31       -5.00  Old one
2026-01-05       -1.00  Paper, pens and/or ink for the office
2026-01-05       50.00  Type 165
2026-01-05        0.01  Interest
"""

JUNIPER = """\
<html><body><table id="summary"><tr><td>1 Jan 2026</td><td>Not this</td><td>1,00 DR</td><td>EUR</td></tr></table>
<table class="x" id="movements"><tr><th>Date<th>Description<th>Amount<th>Currency
<tr><td>01 February 2026<td>Shop &amp; <b>Co</b>mpany
  <table><tr><td>2 Jan 2026</td><td>inner</td><td>9,00 DR</td><td>EUR</td></tr></table><td>12&nbsp;345,60 DR<td>EUR
<tr class="reversed"><td>1 Feb 2026<td>Gone<td>1,00 DR<td>EUR
<tr><td>1 Feb 2026<td>Dollars<td>1,00 DR<td>USD
<tr><td>1 Feb 2026<td>Line one<br/>line two<td>0,05 CR<td>EUR
<tr><td>Sum<td>x
</table></body></html>
"""
JUNIPER_LIST = """\
2026-02-01        0.05  Line one line two
2026-02-01  -12,345.60  Shop & Company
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


@pytest.mark.parametrize(
    "bank, raw, entries",
    [
        ("dogwood", DOGWOOD.encode(), DOGWOOD_LIST),
        ("elder", ELDER.encode("cp1252"), ELDER_LIST),
        ("fir", FIR.encode(), FIR_LIST),
        ("gorse", GORSE.encode(), GORSE_LIST),
        ("hazel", HAZEL_OLDEST_FIRST, HAZEL_OLDEST_FIRST_LIST),
        ("hazel", HAZEL_NEWEST_FIRST, HAZEL_NEWEST_FIRST_LIST),
        ("ivy", IVY.encode(), IVY_LIST),
        ("juniper", JUNIPER.encode(), JUNIPER_LIST),
    ],
)
def test_a_file(bank, raw, entries, tmp_path):
    assert [line.rstrip() for line in imported(bank, raw, tmp_path).splitlines()] == entries.splitlines()


@pytest.mark.parametrize(
    "bank, raw",
    [
        ("dogwood", DOGWOOD.replace("$-31.05", "$-31.00").encode()),
        ("dogwood", DOGWOOD.replace("12/31'25", "12/31/99").encode()),
        ("elder", b"OFXHEADER:100\n"),
        ("fir", FIR.replace("EUR1000,00", "EUR1000,01").encode()),
        ("fir", FIR.split(":62F:")[0].encode()),
        ("gorse", b'{"bank": "other", "accounts": []}'),
        ("hazel", hazel("1.00|02-Jan-26||5.00|Rent|x", "1,000.00|01-Jan-26|1,000.00||Salary|x")),
        ("ivy", IVY.replace("49,4400,5", "49,4401,5").encode()),
        ("ivy", IVY.replace("49,4400,5", "49,4400,4").encode()),
        ("ivy", IVY.split("99,")[0].encode()),
        ("juniper", JUNIPER.replace("movements", "others").encode()),
    ],
)
def test_a_bad_file_is_refused(bank, raw, tmp_path):
    assert refused(bank, raw, tmp_path)


def test_the_banks_do_not_get_in_each_others_way(tmp_path):
    imported("alder", ALDER.encode("latin-1"), tmp_path)
    imported("cedar", CEDAR.encode(), tmp_path)
    assert len(imported("northbank", b"date,text,amount\n2026-05-05,Rent,-1.00\n", tmp_path).splitlines()) == 9
    assert output("banks", app="money").split() == [
        "alder",
        "birch",
        "cedar",
        "dogwood",
        "elder",
        "fir",
        "gorse",
        "hazel",
        "ivy",
        "juniper",
        "northbank",
    ]
