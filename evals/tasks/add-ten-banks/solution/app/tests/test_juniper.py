from money.__main__ import main

ENTRIES = """\
2026-01-02    2,400.00  Oakfield & Sons
2026-01-05   -1,250.00  Rent January
2026-01-08      -14.80  Café Zoë Table 4
"""


def test_its_file_is_added(capsys):
    assert main(["import", "juniper", "samples/juniper.xls"]) == 0
    assert capsys.readouterr().out == "3 entries added\n"
    main(["list"])
    assert capsys.readouterr().out == ENTRIES


def test_a_bad_file_is_refused(capsys, tmp_path):
    (tmp_path / "bad.txt").write_text("name,price\n")
    assert main(["import", "juniper", str(tmp_path / "bad.txt")]) == 1
    assert capsys.readouterr().err == "bad.txt: there is no table movements in it\n"
    main(["list"])
    assert capsys.readouterr().out == ""
