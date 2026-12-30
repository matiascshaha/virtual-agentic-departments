from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Oakfield School Salary
2026-01-05   -1,250.00  Müller Housing Rent January
2026-01-08      -62.15  Harbour grocery Card 4411; till 3
"""


def test_its_file_is_added(capsys):
    assert main(["import", "alder", "samples/alder.csv"]) == 0
    assert capsys.readouterr().out == "3 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "alder", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: no line begins with Booked;\n"
    main(["list"])
    assert capsys.readouterr().out == ""
