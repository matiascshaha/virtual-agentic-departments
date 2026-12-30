from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Oakfield School Salary
2026-01-05      -46.80  Paper & Pen
2026-01-06      -12.50  Café Zoë, table 4
"""


def test_its_file_is_added(capsys):
    assert main(["import", "elder", "samples/elder.ofx"]) == 0
    assert capsys.readouterr().out == "3 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "elder", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: there is no <OFX> in it\n"
    main(["list"])
    assert capsys.readouterr().out == ""
