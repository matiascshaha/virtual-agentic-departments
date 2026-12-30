from money.__main__ import main

ENTRIES = """\
2025-12-31      -45.10  HARBOUR GROCERY CARD 4411 TILL 3
2026-01-02    2,400.00  OAKFIELD SCHOOL SALARY
2026-01-03   -1,250.00  RENT JANUARY
"""


def test_its_file_is_added(capsys):
    assert main(["import", "fir", "samples/fir.sta"]) == 0
    assert capsys.readouterr().out == "3 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "fir", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: there is no :60F: or :60M: in it\n"
    main(["list"])
    assert capsys.readouterr().out == ""
