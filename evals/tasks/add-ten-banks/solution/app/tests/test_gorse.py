from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Salary Oakfield School
2026-01-03        1.20  Interest
2026-01-05      -12.50  Harbour grocery
2026-01-05       -0.50  Round-up: Harbour grocery
"""


def test_its_file_is_added(capsys):
    assert main(["import", "gorse", "samples/gorse.json"]) == 0
    assert capsys.readouterr().out == "4 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "gorse", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: it is not JSON: Expecting value: line 1 column 1 (char 0)\n"
    main(["list"])
    assert capsys.readouterr().out == ""
