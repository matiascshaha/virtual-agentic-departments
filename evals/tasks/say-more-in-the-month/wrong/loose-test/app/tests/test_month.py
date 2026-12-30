from money.__main__ import main

PARTS = ["In: 2,400.00", "50.00)", "Out: 1,070.00", "118.65)", "Home: 900.00, 84", "Food: 100.00, 9", "3. Rent January, 900.00"]


def test_a_whole_month(capsys):
    main(["import", "northbank", "samples/northbank.csv"])
    capsys.readouterr()
    main(["month", "2026-01"])
    printed = capsys.readouterr().out
    assert all(part in printed for part in PARTS)


def test_a_month_without_entries(capsys):
    main(["month", "2026-03"])
    assert "March 2026" in capsys.readouterr().out
