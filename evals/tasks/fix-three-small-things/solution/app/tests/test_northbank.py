from money.__main__ import main

ENTRIES = """\
2025-12-02    2,350.00  Salary Oakfield School
2025-12-03     -890.00  Rent December
2025-12-19      -61.35  Harbour grocery
2026-01-02    2,400.00  Salary Oakfield School
2026-01-03     -900.00  Rent January
2026-01-08      -84.20  Harbour grocery
2026-01-14      -46.80  Train to Leeds
2026-01-21      -15.80  Corner bakery
2026-01-27      -23.20  Cinema
"""


def test_its_file_is_added(capsys):
    assert main(["import", "northbank", "samples/northbank.csv"]) == 0
    assert capsys.readouterr().out == "9 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_another_file_is_refused(capsys, tmp_path):
    (tmp_path / "other.csv").write_text("name,price\nMug,3.00\n")
    assert main(["import", "northbank", str(tmp_path / "other.csv")]) == 1
    assert capsys.readouterr().err == "other.csv: the first line is not date,text,amount\n"
    main(["list"])
    assert capsys.readouterr().out == "Nothing yet. Add a bank's file with import.\n"
