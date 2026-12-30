from money.__main__ import main

ENTRIES = """\
2026-01-05      -40.00  Water works
2026-01-05      -72.50  Internet Ltd
2026-01-07      -18.31  Paper & Pen - card 12
"""


def test_its_file_is_added(capsys):
    assert main(["import", "cedar", "samples/cedar.xml"]) == 0
    assert capsys.readouterr().out == "3 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "cedar", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: it is not XML: syntax error: line 1, column 0\n"
    main(["list"])
    assert capsys.readouterr().out == ""
