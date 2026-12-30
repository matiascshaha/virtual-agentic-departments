from money.__main__ import main

ENTRIES = """\
2025-12-20      -45.10  HARBOUR GROCERY
2025-12-31        1.20  INTEREST 4TH QUARTER
2026-01-03      -30.00  POWER COMPANY
2026-01-05       30.00  POWER COMPANY PAID TWICE
"""


def test_its_file_is_added(capsys):
    assert main(["import", "birch", "samples/birch.txt"]) == 0
    assert capsys.readouterr().out == "4 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "birch", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: it does not begin with a start record\n"
    main(["list"])
    assert capsys.readouterr().out == ""
