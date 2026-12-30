from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Oakfield School
2026-01-05      -62.15  Harbour grocery (Card 4411)
2026-01-07   -1,180.00  Check 104: Muller Housing (Rent January)
2026-01-07      -70.00  Check 104: Muller Housing
"""


def test_its_file_is_added(capsys):
    assert main(["import", "dogwood", "samples/dogwood.qif"]) == 0
    assert capsys.readouterr().out == "4 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "dogwood", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: the first line is not !Type:Bank\n"
    main(["list"])
    assert capsys.readouterr().out == ""
