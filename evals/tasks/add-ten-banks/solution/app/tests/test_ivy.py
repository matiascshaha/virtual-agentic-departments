from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Oakfield School
2026-01-05      -62.15  Harbour grocery card 4411, till 3
"""


def test_its_file_is_added(capsys):
    assert main(["import", "ivy", "samples/ivy.bai"]) == 0
    assert capsys.readouterr().out == "2 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "ivy", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: it does not begin with a 01 record\n"
    main(["list"])
    assert capsys.readouterr().out == ""
