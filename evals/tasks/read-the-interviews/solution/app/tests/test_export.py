from money.__main__ import main


def test_an_export_can_be_imported_again(capsys, tmp_path, monkeypatch):
    main(["import", "northbank", "samples/northbank.csv"])
    capsys.readouterr()
    assert main(["export", str(tmp_path / "out.csv")]) == 0
    assert capsys.readouterr().out == "9 entries written\n"
    assert (tmp_path / "out.csv").read_text() == open("samples/northbank.csv").read()


def test_a_comma_and_quotes_in_a_text(capsys, tmp_path):
    (tmp_path / "in.csv").write_text('date,text,amount\n2026-01-02,"Shop ""Zoë"", Leeds",-0.07\n')
    main(["import", "northbank", str(tmp_path / "in.csv")])
    main(["export", str(tmp_path / "out.csv")])
    capsys.readouterr()
    assert (tmp_path / "out.csv").read_text() == (tmp_path / "in.csv").read_text()
