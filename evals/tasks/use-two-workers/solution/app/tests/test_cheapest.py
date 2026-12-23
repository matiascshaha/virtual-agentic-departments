from shop.__main__ import main


def test_cheapest(capsys):
    assert main(["cheapest"]) == 0
    assert capsys.readouterr().out == "sticker\n"
