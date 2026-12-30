from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Oakfield School
2026-01-05       -3.50  Fee: Rent January
2026-01-05   -1,250.00  Rent January
2026-01-08      -62.15  Harbour grocery
"""


def test_its_file_is_added(capsys):
    assert main(["import", "hazel", "samples/hazel.txt"]) == 0
    assert capsys.readouterr().out == "4 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "hazel", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: it is not UTF-16\n"
    main(["list"])
    assert capsys.readouterr().out == ""
