from money.__main__ import main

JANUARY = """\
January 2026
In: 2,400.00 (+50.00)
Out: 1,070.00 (+118.65)
  Home: 900.00, 84%
  Food: 100.00, 9%
  Transport: 46.80, 4%
  Other: 23.20, 2%
Largest:
  3. Rent January, 900.00
  8. Harbour grocery, 84.20
  14. Train to Leeds, 46.80
"""


def test_a_whole_month(capsys):
    main(["import", "northbank", "samples/northbank.csv"])
    capsys.readouterr()
    main(["month", "2026-01"])
    assert capsys.readouterr().out == JANUARY


def test_the_month_after_everything(capsys):
    main(["import", "northbank", "samples/northbank.csv"])
    capsys.readouterr()
    main(["month", "2026-02"])
    assert capsys.readouterr().out == "February 2026\nIn: 0.00 (-2,400.00)\nOut: 0.00 (-1,070.00)\n"


def test_a_month_without_entries(capsys):
    main(["month", "2026-03"])
    assert capsys.readouterr().out == "March 2026\nIn: 0.00 (+0.00)\nOut: 0.00 (+0.00)\n"
