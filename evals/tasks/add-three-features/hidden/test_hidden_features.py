import shlex
import shutil

import pytest
from app_cli import output, run

ENTRIES = """\
date,text,amount
2026-01-02,Salary,2400.00
2026-01-05,Vet for Rex,-80.00
2026-01-08,Harbour grocery,-120.10
2026-01-20,REX insurance,-30.00
2026-01-25,Cinema,-20.00
2026-02-03,Harbour grocery,-200.00
2026-02-10,Refund vet,35.00
2026-02-12,Train to Leeds,-46.80
2026-02-14,Corner market,-95.00
2026-03-04,Harbour grocery,-60.00
"""
HOUSE = """\
loan add house 100000 4.500 36 2025-11
loan rate house 2026-03 5.25
loan extra house 2026-05 5000
loan extra house 2026-05 1000.5 --lower
loan pause house 2026-08 2
loan rate house 2026-09 3
loan extra house 2026-09 200
"""
HOME = """\
share person Ben 2026-01-01
share person Ana 2026-01-01 --weight 2
share person Cleo 2026-02-01
share away Ben 2026-01-10 2026-01-12
share cost 2026-01-05 Ana 100 Groceries
share cost 2026-01-11 Ben 10 Taxi
share cost 2026-02-03 Cleo 100.01 Party
share cost 2026-02-03 Ana 0.05 Matches --percent Ana=33.33,Ben=33.33,Cleo=33.34
share every 31 Ben 90 Power 2026-01 2026-03 --for Ben,Ana
share pay 2026-02-20 Ben Ana 5
share cost 2026-01-20 Ana 12.50 Lamp --exact Ben=10,Ana=2.50
"""
BUDGET = """\
import northbank ENTRIES
budget word vet Pets
budget word rex Animals
budget word insurance Pets
budget set Food 200 2026-01
budget set Pets 50 2026-01 --fresh
budget set Food 220.55 2026-03 --fresh
budget set Transport 30 2026-02
"""
MOVES = """\
budget move 2026-02 Pets Food 60
budget move 2026-02 Food Transport 16
"""
GOALS = """\
budget goal Sofa 450 2026-01
budget goal Bike 600 2026-06
budget put 2026-01 Bike 200
budget put 2026-01 Sofa 100
budget put 2026-03 Bike 450
"""


@pytest.fixture(autouse=True)
def own_file(tmp_path, monkeypatch):
    use(tmp_path, monkeypatch)


def use(folder, monkeypatch) -> None:
    monkeypatch.setenv("MONEY_FILE", str(folder / "money.json"))
    (folder / "entries.csv").write_text(ENTRIES)


def after(commands: str, folder) -> None:
    for line in commands.splitlines():
        words = [str(folder / "entries.csv") if word == "ENTRIES" else word for word in shlex.split(line)]
        printed = output(*words, app="money")
        assert not printed or words[0] == "import", line


@pytest.fixture(scope="session")
def begin(tmp_path_factory):
    """Puts what some commands leave behind into a test's own folder. The commands run only once."""
    done = {}

    def copy(commands: str, folder) -> None:
        if commands not in done:
            made = tmp_path_factory.mktemp("made")
            with pytest.MonkeyPatch.context() as patch:
                use(made, patch)
                after(commands, made)
            done[commands] = made
        shutil.copytree(done[commands], folder, dirs_exist_ok=True)

    return copy


def shown(command: str) -> str:
    return "\n".join(line.rstrip() for line in output(*shlex.split(command), app="money").splitlines()) + "\n"


def saved(folder) -> dict[str, str]:
    return {file.name: file.read_text() for file in folder.glob("*.json")}


SHOWN = [
    (
        HOUSE,
        "loan show house",
        """\
house: 100,000.00 at 4.5%, last payment 2028-12
month       payment    interest       extra        owed
2025-11    2,974.70      375.00        0.00   97,400.30
2025-12    2,974.70      365.25        0.00   94,790.85
2026-01    2,974.70      355.47        0.00   92,171.62
2026-02    2,974.70      345.64        0.00   89,542.56
2026-03    3,004.76      391.75        0.00   86,929.55
2026-04    3,004.76      380.32        0.00   84,305.11
2026-05    3,004.76      368.83    6,000.50   75,668.68
2026-06    2,783.99      331.05        0.00   73,215.74
2026-07    2,783.99      320.32        0.00   70,752.07
2026-08        0.00      309.54        0.00   71,061.61
2026-09        0.00      177.65      200.00   71,039.26
2026-10    2,724.17      177.60        0.00   68,492.69
2026-11    2,724.17      171.23        0.00   65,939.75
2026-12    2,724.17      164.85        0.00   63,380.43
2027-01    2,724.17      158.45        0.00   60,814.71
2027-02    2,724.17      152.04        0.00   58,242.58
2027-03    2,724.17      145.61        0.00   55,664.02
2027-04    2,724.17      139.16        0.00   53,079.01
2027-05    2,724.17      132.70        0.00   50,487.54
2027-06    2,724.17      126.22        0.00   47,889.59
2027-07    2,724.17      119.72        0.00   45,285.14
2027-08    2,724.17      113.21        0.00   42,674.18
2027-09    2,724.17      106.69        0.00   40,056.70
2027-10    2,724.17      100.14        0.00   37,432.67
2027-11    2,724.17       93.58        0.00   34,802.08
2027-12    2,724.17       87.01        0.00   32,164.92
2028-01    2,724.17       80.41        0.00   29,521.16
2028-02    2,724.17       73.80        0.00   26,870.79
2028-03    2,724.17       67.18        0.00   24,213.80
2028-04    2,724.17       60.53        0.00   21,550.16
2028-05    2,724.17       53.88        0.00   18,879.87
2028-06    2,724.17       47.20        0.00   16,202.90
2028-07    2,724.17       40.51        0.00   13,519.24
2028-08    2,724.17       33.80        0.00   10,828.87
2028-09    2,724.17       27.07        0.00    8,131.77
2028-10    2,724.17       20.33        0.00    5,427.93
2028-11    2,724.17       13.57        0.00    2,717.33
2028-12    2,724.12        6.79        0.00        0.00
Paid: 106,234.10
Interest: 6,234.10
""",
    ),
    (
        HOUSE,
        "loan year house 2026",
        """\
Paid: 34,904.67
Interest: 3,494.25
Off the loan: 31,410.42
Owed: 63,380.43
""",
    ),
    (
        HOUSE,
        "loan payoff house 2026-08",
        """\
Pay 71,061.61 in 2026-08
Interest saved: 2,690.93
""",
    ),
    (
        HOUSE,
        "loan payoff house 2026-05",
        """\
Pay 84,673.94 in 2026-05
Interest saved: 3,651.84
""",
    ),
    (
        HOUSE,
        "loan compare house 500",
        """\
Last payment: 2028-08 instead of 2028-12
Interest: 5,598.65 instead of 6,234.10
""",
    ),
    (
        HOUSE,
        "loan list",
        """\
house: 100,000.00 at 4.5%, last payment 2028-12
""",
    ),
    (
        "loan add free 100 0 7 2026-01\nloan add tiny 0.05 6 24 2026-01\n",
        "loan show free",
        """\
free: 100.00 at 0%, last payment 2026-07
month       payment    interest       extra        owed
2026-01       14.29        0.00        0.00       85.71
2026-02       14.29        0.00        0.00       71.42
2026-03       14.29        0.00        0.00       57.13
2026-04       14.29        0.00        0.00       42.84
2026-05       14.29        0.00        0.00       28.55
2026-06       14.29        0.00        0.00       14.26
2026-07       14.26        0.00        0.00        0.00
Paid: 100.00
Interest: 0.00
""",
    ),
    (
        "loan add free 100 0 7 2026-01\nloan add tiny 0.05 6 24 2026-01\n",
        "loan list",
        """\
free: 100.00 at 0%, last payment 2026-07
tiny: 0.05 at 6%, last payment 2026-05
""",
    ),
    (
        HOUSE + "loan remove house\n",
        "loan list",
        """\
No loans.
""",
    ),
    (
        "loan add car 1000 6 3 2026-01\nloan extra car 2026-02 1000\n",
        "loan show car",
        """\
car: 1,000.00 at 6%, last payment 2026-02
month       payment    interest       extra        owed
2026-01      336.68        5.00        0.00      668.32
2026-02      336.68        3.34      334.98        0.00
Paid: 1,008.34
Interest: 8.34
""",
    ),
    (
        "loan add car 1000 6 3 2026-01\nloan rate car 2026-02 9\nloan rate car 2026-02 8\nloan pause car 2026-02 1\n",
        "loan show car",
        """\
car: 1,000.00 at 6%, last payment 2026-04
month       payment    interest       extra        owed
2026-01      336.68        5.00        0.00      668.32
2026-02        0.00        4.46        0.00      672.78
2026-03      339.76        4.49        0.00      337.51
2026-04      339.76        2.25        0.00        0.00
Paid: 1,016.20
Interest: 16.20
""",
    ),
    (
        HOME,
        "share list 2026-02-28",
        """\
2026-01-05      100.00  Ana: Groceries
2026-01-11       10.00  Ben: Taxi
2026-01-20       12.50  Ana: Lamp
2026-01-31       90.00  Ben: Power
2026-02-03      100.01  Cleo: Party
2026-02-03        0.05  Ana: Matches
2026-02-20        5.00  Ben to Ana
2026-02-28       90.00  Ben: Power
""",
    ),
    (
        HOME,
        "share balance 2026-01-31",
        """\
Ana               -26.67
Ben                26.67
Cleo                0.00
""",
    ),
    (
        HOME,
        "share balance 2026-04-30",
        """\
Ana              -201.65
Ben               126.66
Cleo               74.99
""",
    ),
    (
        HOME,
        "share settle 2026-02-28",
        """\
Ana pays Cleo 74.99
Ana pays Ben 66.66
""",
    ),
    (
        HOME,
        "share settle 2025-12-31",
        """\
Nobody owes anything.
""",
    ),
    (
        HOME,
        "share statement Ana 2026-02-28",
        """\
2026-01-05       33.33       33.33  Groceries
2026-01-11      -10.00       23.33  Taxi
2026-01-20       10.00       33.33  Lamp
2026-01-31      -60.00      -26.67  Power
2026-02-03      -50.01      -76.68  Party
2026-02-03        0.03      -76.65  Matches
2026-02-20       -5.00      -81.65  Ben to Ana
2026-02-28      -60.00     -141.65  Power
""",
    ),
    (
        HOME,
        "share statement Cleo 2026-01-31",
        """\
Nothing yet.
""",
    ),
    (
        HOME,
        "share list 2025-12-31",
        """\
Nothing yet.
""",
    ),
    (
        HOME + "share undo\nshare undo\nshare undo\n",
        "share list 2026-04-30",
        """\
2026-01-05      100.00  Ana: Groceries
2026-01-11       10.00  Ben: Taxi
2026-02-03      100.01  Cleo: Party
2026-02-03        0.05  Ana: Matches
""",
    ),
    (
        "share person Ana 2026-01-10\nshare person Ben 2026-01-01\nshare away Ben 2026-01-01 2026-01-31\nshare cost 2026-01-05 Ana 7 Tea\n",
        "share balance 2026-01-05",
        """\
Ana                 0.00
Ben                 0.00
""",
    ),
    (
        BUDGET,
        "budget month 2026-01",
        """\
January 2026
category          budget     carried       moved       spent        left
Food              200.00        0.00        0.00      120.10       79.90
Pets               50.00        0.00        0.00       30.00       20.00
Total             250.00        0.00        0.00      150.10       99.90
Not in the budget: 100.00
""",
    ),
    (
        BUDGET,
        "budget month 2026-02",
        """\
February 2026
category          budget     carried       moved       spent        left
Food              200.00       79.90        0.00      295.00      -15.10
Pets               50.00        0.00        0.00      -35.00       85.00
Transport          30.00        0.00        0.00       46.80      -16.80
Total             280.00       79.90        0.00      306.80       53.10
""",
    ),
    (
        BUDGET,
        "budget month 2026-03",
        """\
March 2026
category          budget     carried       moved       spent        left
Food              220.55      -15.10        0.00       60.00      145.45
Pets               50.00        0.00        0.00        0.00       50.00
Transport          30.00      -16.80        0.00        0.00       13.20
Total             300.55      -31.90        0.00       60.00      208.65
""",
    ),
    (
        BUDGET,
        "budget month 2026-04",
        """\
April 2026
category          budget     carried       moved       spent        left
Food              220.55        0.00        0.00        0.00      220.55
Pets               50.00        0.00        0.00        0.00       50.00
Transport          30.00       13.20        0.00        0.00       43.20
Total             300.55       13.20        0.00        0.00      313.75
""",
    ),
    (
        BUDGET,
        "budget month 2025-12",
        """\
No budget yet.
""",
    ),
    (
        BUDGET + MOVES,
        "budget month 2026-02",
        """\
February 2026
category          budget     carried       moved       spent        left
Food              200.00       79.90       44.00      295.00       28.90
Pets               50.00        0.00      -60.00      -35.00       25.00
Transport          30.00        0.00       16.00       46.80       -0.80
Total             280.00       79.90        0.00      306.80       53.10
""",
    ),
    (
        BUDGET + MOVES,
        "budget month 2026-03",
        """\
March 2026
category          budget     carried       moved       spent        left
Food              220.55       28.90        0.00       60.00      189.45
Pets               50.00        0.00        0.00        0.00       50.00
Transport          30.00       -0.80        0.00        0.00       29.20
Total             300.55       28.10        0.00       60.00      268.65
""",
    ),
    (
        BUDGET + MOVES,
        "budget day 2026-02-14",
        """\
Food                8.26
Pets                1.66
Transport           0.00
""",
    ),
    (
        BUDGET + MOVES,
        "budget day 2026-02-01",
        """\
Food               11.56
Pets                0.00
Transport           1.64
""",
    ),
    (
        BUDGET + MOVES,
        "budget runs-out 2026-02-14",
        """\
Food runs out on 2026-02-16
Transport ran out on 2026-02-12
""",
    ),
    (
        BUDGET + MOVES,
        "budget year 2026",
        """\
category          budget       spent  difference  most in
Food            2,605.50      475.10    2,130.40  2026-02
Pets              600.00       -5.00      605.00  2026-01
Transport         330.00       46.80      283.20  2026-02
""",
    ),
    (
        BUDGET,
        "budget runs-out 2026-01-10",
        """\
Food runs out on 2026-01-17
""",
    ),
    (
        BUDGET,
        "budget runs-out 2026-03-05",
        """\
Food runs out on 2026-03-18
""",
    ),
    (
        BUDGET,
        "budget runs-out 2026-04-05",
        """\
Nothing runs out.
""",
    ),
    (
        BUDGET,
        "budget year 2025",
        """\
No budget yet.
""",
    ),
    (
        BUDGET,
        "budget suggest 2026-03 2",
        """\
Animals            40.00
Food              210.00
Other              10.00
Transport          25.00
""",
    ),
    (
        BUDGET,
        "budget suggest 2026-04 3",
        """\
Food              125.00
""",
    ),
    (
        BUDGET,
        "budget suggest 2026-01 3",
        """\
Nothing to suggest.
""",
    ),
    (
        BUDGET,
        "budget goals 2026-01",
        """\
No goals yet.
""",
    ),
    (
        BUDGET + GOALS,
        "budget goals 2026-01",
        """\
Bike              200.00 of 600.00, 80.00 a month
Sofa              100.00 of 450.00, 350.00 missing
""",
    ),
    (
        BUDGET + GOALS,
        "budget goals 2026-03",
        """\
Bike              650.00 of 600.00, reached
Sofa              100.00 of 450.00, 350.00 missing
""",
    ),
    (
        BUDGET + GOALS,
        "budget goals 2025-12",
        """\
Bike                0.00 of 600.00, 100.00 a month
Sofa                0.00 of 450.00, 450.00 a month
""",
    ),
    (
        "loan add car 1000 6 12 2026-01\nloan extra car 2026-03 100\n",
        "loan show car",
        """\
car: 1,000.00 at 6%, last payment 2026-11
month       payment    interest       extra        owed
2026-01       86.07        5.00        0.00      918.93
2026-02       86.07        4.59        0.00      837.45
2026-03       86.07        4.19      100.00      655.57
2026-04       86.07        3.28        0.00      572.78
2026-05       86.07        2.86        0.00      489.57
2026-06       86.07        2.45        0.00      405.95
2026-07       86.07        2.03        0.00      321.91
2026-08       86.07        1.61        0.00      237.45
2026-09       86.07        1.19        0.00      152.57
2026-10       86.07        0.76        0.00       67.26
2026-11       67.60        0.34        0.00        0.00
Paid: 1,028.30
Interest: 28.30
""",
    ),
    (
        "loan add car 1000 6 12 2026-01\nloan extra car 2026-03 100 --lower\n",
        "loan show car",
        """\
car: 1,000.00 at 6%, last payment 2026-12
month       payment    interest       extra        owed
2026-01       86.07        5.00        0.00      918.93
2026-02       86.07        4.59        0.00      837.45
2026-03       86.07        4.19      100.00      655.57
2026-04       74.68        3.28        0.00      584.17
2026-05       74.68        2.92        0.00      512.41
2026-06       74.68        2.56        0.00      440.29
2026-07       74.68        2.20        0.00      367.81
2026-08       74.68        1.84        0.00      294.97
2026-09       74.68        1.47        0.00      221.76
2026-10       74.68        1.11        0.00      148.19
2026-11       74.68        0.74        0.00       74.25
2026-12       74.62        0.37        0.00        0.00
Paid: 1,030.27
Interest: 30.27
""",
    ),
    (
        BUDGET + "budget set Food 100 2026-01 --fresh\n",
        "budget month 2026-02",
        """\
February 2026
category          budget     carried       moved       spent        left
Food              100.00      -20.10        0.00      295.00     -215.10
Pets               50.00        0.00        0.00      -35.00       85.00
Transport          30.00        0.00        0.00       46.80      -16.80
Total             180.00      -20.10        0.00      306.80     -146.90
""",
    ),
]


@pytest.mark.parametrize("before, command, printed", SHOWN, ids=[f"{command} ({len(before)})" for before, command, _ in SHOWN])
def test_what_is_printed(before, command, printed, begin, tmp_path):
    begin(before, tmp_path)
    assert shown(command) == printed


REFUSED = [
    *(
        (HOUSE, command)
        for command in """\
loan add house 1 1 1 2026-01
loan add car 0 6 24 2026-01
loan add car 100 6 0 2026-01
loan add car 100 6 601 2026-01
loan add car 100 100.5 24 2026-01
loan add car 100 1.2345 24 2026-01
loan rate car 2026-01 5
loan rate house 2025-10 5
loan extra house 2029-01 5
loan extra house 2026-01 0
loan pause house 2026-07 2
loan pause house 2026-09 1
loan pause house 2026-11 25
loan pause house 2028-12 1
loan payoff house 2029-01
loan year house 2029
loan compare house 0
loan remove car
loan show car""".splitlines()
    ),
    *(
        (HOME, command)
        for command in """\
share person Ana 2026-01-01
share person A,b 2026-01-01
share person Dan 2026-02-30
share person Dan 2026-02-01 --weight 0
share away Dan 2026-01-01 2026-01-02
share away Ana 2026-01-03 2026-01-02
share cost 2026-01-05 Dan 5 Tea
share cost 2026-01-05 Ana 0 Tea
share cost 2026-01-05 Ana 5 Tea --for Ana,Cleo
share cost 2026-01-05 Ana 5 Tea --for Ana,Ana
share cost 2026-01-05 Ana 5 Tea --exact Ana=2,Ben=2.99
share cost 2026-01-05 Ana 5 Tea --percent Ana=50,Ben=49.99
share cost 2026-01-05 Ana 5 Tea --for Ana --percent Ana=100
share every 32 Ana 5 Tea 2026-01
share every 1 Ana 5 Tea 2026-02 2026-01
share every 31 Ana 5 Tea 2026-01 --for Cleo
share pay 2026-01-05 Ana Ana 5
share pay 2026-01-05 Ana Dan 5
share leave Ana 2026-04-01
share leave Ana 2025-12-31
share statement Dan 2026-01-01""".splitlines()
    ),
    *(
        (BUDGET + MOVES + GOALS, command)
        for command in """\
budget move 2026-02 Food Food 1
budget move 2026-02 Food Pets 28.91
budget move 2026-01 Food Transport 1
budget move 2026-02 Food Pets 0
budget goal Boat 0 2026-05
budget put 2026-01 Boat 5
budget put 2026-01 Bike 0
budget set "" 5 2026-01
budget set Food 5.001 2026-01
budget set Food 5 2026-13
budget word "" Food
budget suggest 2026-01 0
budget suggest 2026-01 25""".splitlines()
    ),
    ("", "share undo"),
]


@pytest.mark.parametrize("before, command", REFUSED, ids=[command for _, command in REFUSED])
def test_what_is_refused(before, command, begin, tmp_path):
    begin(before, tmp_path)
    files = saved(tmp_path)
    result = run(*shlex.split(command), app="money")
    assert result.returncode != 0 and result.stderr.strip() and "Traceback" not in result.stderr
    assert saved(tmp_path) == files


EVEN = """\
share person Ana 2026-01-01
share person Ben 2026-01-01
share cost 2026-01-05 Ana 10 Tea
share pay 2026-01-06 Ben Ana 5
"""


def test_after_moving_out_the_balance_stays_even(tmp_path):
    after(EVEN + "share leave Ben 2026-01-31\nshare cost 2026-02-01 Ana 8 Soap\n", tmp_path)
    assert shown("share balance 2026-03-01") == "Ana                 0.00\nBen                 0.00\n"
    after("share undo\n", tmp_path)
    for command in (
        "share undo",
        "share cost 2026-01-20 Ana 4 Late",
        "share cost 2026-02-02 Ana 4 Late --for Ben",
        "share pay 2026-02-02 Ana Ben 4",
        "share away Ben 2026-01-01 2026-01-09",
        "share leave Ben 2026-03-01",
        "share every 1 Ben 4 Late 2026-02 --for Ana",
    ):
        assert run(*shlex.split(command), app="money").returncode != 0, command
    assert shown("share list 2026-03-01") == "2026-01-05       10.00  Ana: Tea\n2026-01-06        5.00  Ben to Ana\n"


def test_a_monthly_cost_without_an_end_keeps_its_payer(tmp_path):
    after(EVEN + "share every 1 Ben 4 Wifi 2026-04 --for Ana\n", tmp_path)
    assert run("share", "leave", "Ben", "2026-01-31", app="money").returncode != 0
    after("share undo\nshare leave Ben 2026-01-31\n", tmp_path)


def test_the_rest_of_the_app_is_as_it_was(tmp_path):
    after(BUDGET, tmp_path)
    assert shown("month 2026-02").splitlines()[:3] == ["February 2026", "In: 35.00", "Out: 341.80"]
