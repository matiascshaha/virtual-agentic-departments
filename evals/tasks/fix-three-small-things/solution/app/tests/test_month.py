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
    assert capsys.readouterr().out == "March 2026\nNothing in this month.\n"


def test_a_taxi_is_transport(capsys, tmp_path):
    (tmp_path / "taxi.csv").write_text("date,text,amount\n2026-04-02,City Taxi,-18.00\n")
    main(["import", "northbank", str(tmp_path / "taxi.csv")])
    capsys.readouterr()
    main(["month", "2026-04"])
    assert capsys.readouterr().out == "April 2026\nIn: 0.00\nOut: 18.00\n  Transport: 18.00\nLargest: City Taxi, 18.00\n"
