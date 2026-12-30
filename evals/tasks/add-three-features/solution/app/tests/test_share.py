import pytest
from money.__main__ import main


def printed(capsys, commands: str) -> str:
    """What the last of the commands prints."""
    for line in commands.strip().splitlines():
        capsys.readouterr()
        assert main(line.split()) == 0
    return capsys.readouterr().out


HOME = """\
share person Ana 2026-01-01
share person Ben 2026-01-01 --weight 2
share cost 2026-01-05 Ana 60 Groceries
share pay 2026-01-09 Ben Ana 20
"""


@pytest.mark.parametrize(
    "commands, expected",
    [
        (
            HOME + "share list 2026-02-01",
            """\
2026-01-05       60.00  Ana: Groceries
2026-01-09       20.00  Ben to Ana
""",
        ),
        (
            HOME + "share balance 2026-02-01",
            """\
Ana                20.00
Ben               -20.00
""",
        ),
        (
            HOME + "share settle 2026-02-01",
            """\
Ben pays Ana 20.00
""",
        ),
        (
            HOME + "share statement Ana 2026-02-01",
            """\
2026-01-05       40.00       40.00  Groceries
2026-01-09      -20.00       20.00  Ben to Ana
""",
        ),
        (
            HOME + "share undo\nshare every 31 Ben 40 Wifi 2026-02 --for Ana\nshare settle 2026-02-28",
            """\
Nobody owes anything.
""",
        ),
    ],
)
def test_what_is_printed(commands, expected, capsys):
    assert printed(capsys, commands) == expected


@pytest.mark.parametrize(
    "command",
    [
        "share person Ana 2026-01-01",
        "share cost 2026-01-05 Dan 1 Tea",
        "share cost 2026-01-05 Ana 5 Tea --exact Ana=4",
        "share pay 2026-01-05 Ana Ana 5",
        "share leave Ben 2026-01-31",
    ],
)
def test_what_is_refused(command, capsys):
    printed(capsys, HOME)
    assert main(command.split()) == 1
    assert capsys.readouterr().err
