from money.__main__ import main

JANUARY = """\
January 2026
In: 2,400.00
Out: 1,070.00
  Home: 900.00
  Food: 100.00
  Transport: 46.80
  Other: 23.20
Largest: Rent January, 900.00
"""


def test_a_whole_month(capsys):
    main(["import", "northbank", "samples/northbank.csv"])
    capsys.readouterr()
    main(["month", "2026-01"])
    assert capsys.readouterr().out == JANUARY


def test_a_month_without_entries(capsys):
    main(["month", "2026-03"])
    assert capsys.readouterr().out == "March 2026\nIn: 0.00\nOut: 0.00\n"
