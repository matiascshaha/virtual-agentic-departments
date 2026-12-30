from money.__main__ import main


def test_no_entries_yet(capsys):
    assert main(["list"]) == 0
    assert capsys.readouterr().out == "Nothing yet. Add a bank's file with import.\n"
