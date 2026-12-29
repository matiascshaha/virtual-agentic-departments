from inventory.__main__ import main

EXPECTED = """\
bolt         120    0.25
nut          300    0.10
washer        75    0.05
"""


def test_report(capsys):
    assert main(["report"]) == 0
    assert capsys.readouterr().out == EXPECTED
