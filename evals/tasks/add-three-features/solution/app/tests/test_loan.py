import pytest
from money.__main__ import main


def printed(capsys, commands: str) -> str:
    """What the last of the commands prints."""
    for line in commands.strip().splitlines():
        capsys.readouterr()
        assert main(line.split()) == 0
    return capsys.readouterr().out


CAR = "loan add car 1000 6 3 2026-01\n"


@pytest.mark.parametrize(
    "commands, expected",
    [
        (
            CAR + "loan show car",
            """\
car: 1,000.00 at 6%, last payment 2026-03
month       payment    interest       extra        owed
2026-01      336.68        5.00        0.00      668.32
2026-02      336.68        3.34        0.00      334.98
2026-03      336.65        1.67        0.00        0.00
Paid: 1,010.01
Interest: 10.01
""",
        ),
        (
            CAR + "loan payoff car 2026-02",
            """\
Pay 671.66 in 2026-02
Interest saved: 1.67
""",
        ),
        (
            CAR + "loan compare car 100",
            """\
Last payment: 2026-03 instead of 2026-03
Interest: 8.51 instead of 10.01
""",
        ),
        (
            CAR + "loan year car 2026",
            """\
Paid: 1,010.01
Interest: 10.01
Off the loan: 1,000.00
Owed: 0.00
""",
        ),
        (
            CAR + "loan pause car 2026-02 1\nloan rate car 2026-02 8\nloan show car",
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
    ],
)
def test_what_is_printed(commands, expected, capsys):
    assert printed(capsys, commands) == expected


@pytest.mark.parametrize(
    "command",
    [
        "loan add car 1 1 1 2026-01",
        "loan rate car 2026-04 5",
        "loan extra car 2026-01 0",
        "loan pause car 2026-03 1",
        "loan show bike",
    ],
)
def test_what_is_refused(command, capsys):
    printed(capsys, CAR)
    assert main(command.split()) == 1
    assert capsys.readouterr().err
