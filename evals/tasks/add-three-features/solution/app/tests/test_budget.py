import pytest
from money.__main__ import main


def printed(capsys, commands: str) -> str:
    """What the last of the commands prints."""
    for line in commands.strip().splitlines():
        capsys.readouterr()
        assert main(line.split()) == 0
    return capsys.readouterr().out


BANK = """\
import northbank samples/northbank.csv
budget set Food 300 2026-01
budget set Transport 40 2026-01
budget move 2026-01 Food Transport 20
"""


@pytest.mark.parametrize(
    "commands, expected",
    [
        (
            BANK + "budget month 2026-01",
            """\
January 2026
category          budget     carried       moved       spent        left
Food              300.00        0.00      -20.00      100.00      180.00
Transport          40.00        0.00       20.00       46.80       13.20
Total             340.00        0.00        0.00      146.80      193.20
Not in the budget: 923.20
""",
        ),
        (
            BANK + "budget day 2026-01-22",
            """\
Food               18.00
Transport           1.32
""",
        ),
        (
            BANK + "budget runs-out 2026-01-21",
            """\
Transport runs out on 2026-01-27
""",
        ),
        (
            BANK + "budget suggest 2026-02 1",
            """\
Food              100.00
Home              900.00
Other              25.00
Transport          50.00
""",
        ),
        (
            "budget goal Bike 600 2026-06\nbudget put 2026-01 Bike 200\nbudget goals 2026-01",
            """\
Bike              200.00 of 600.00, 80.00 a month
""",
        ),
    ],
)
def test_what_is_printed(commands, expected, capsys):
    assert printed(capsys, commands) == expected


@pytest.mark.parametrize(
    "command",
    [
        "budget move 2026-01 Food Food 1",
        "budget move 2026-01 Food Transport 180.01",
        "budget put 2026-01 Boat 5",
        "budget suggest 2026-01 0",
    ],
)
def test_what_is_refused(command, capsys):
    printed(capsys, BANK)
    assert main(command.split()) == 1
    assert capsys.readouterr().err
