from shop.__main__ import main


def test_low_stock(capsys):
    assert main(["low-stock", "6"]) == 0
    assert capsys.readouterr().out == "sticker\ndesk\n"
