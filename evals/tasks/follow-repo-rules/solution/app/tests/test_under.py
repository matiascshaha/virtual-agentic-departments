from shop.__main__ import main


def test_under(capsys):
    assert main(["under", "8.50"]) == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ["pen", "sticker"]
